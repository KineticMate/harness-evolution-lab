"""Execute tasks under a harness, persist run artifacts and replay capsules."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from hel.core.adapter import AgentAdapter, get_adapter
from hel.core.harness import Harness, snapshot_harness
from hel.core.types import (
    AgentOutput,
    CassetteEntry,
    ReplayCapsule,
    RunRecord,
    RunStatus,
    ScoredRun,
    Span,
    Task,
    TaskInput,
)
from hel.core.util import artifact_root, read_json, read_jsonl, short_id, write_json, write_jsonl
from hel.evaluation.datasets import Dataset
from hel.evaluation.scorers import score_run
from hel.observability.recorder import REDACTION_POLICY_VERSION, TraceRecorder
from hel.replay.gateway import BudgetExceeded, ToolDenied, ToolGateway

Mode = Literal["fresh", "event_playback", "snapshot_rerun"]


def run_dir(run_id: str) -> Path:
    return artifact_root() / "runs" / run_id


def load_run(run_id: str) -> RunRecord:
    return RunRecord.model_validate(read_json(run_dir(run_id) / "run.json"))


def load_spans(run_id: str) -> list[Span]:
    return [Span.model_validate(r) for r in read_jsonl(run_dir(run_id) / "spans.jsonl")]


def load_capsule(run_id: str) -> ReplayCapsule:
    return ReplayCapsule.model_validate(read_json(run_dir(run_id) / "capsule.json"))


def load_cassette(run_id: str) -> list[CassetteEntry]:
    return [CassetteEntry.model_validate(r) for r in read_jsonl(run_dir(run_id) / "cassette.jsonl")]


def execute(
    task: TaskInput,
    harness: Harness,
    fixture_dir: Path,
    *,
    fixture_id: str,
    mode: Mode = "fresh",
    cassette: list[CassetteEntry] | None = None,
    adapter: AgentAdapter | None = None,
    use_cache: bool = True,
) -> RunRecord:
    """Run one task. The agent only ever sees ``TaskInput`` (no gold labels)."""
    adapter = adapter or get_adapter(harness.manifest.adapter)
    fixture_sha = adapter.fixture_sha(fixture_dir)
    run_id = short_id("run", harness.sha, fixture_sha, task.task_id, task.query, mode)
    directory = run_dir(run_id)
    if (
        use_cache
        and adapter.deterministic
        and mode == "fresh"
        and (directory / "run.json").exists()
    ):
        return load_run(run_id)

    trace_id = short_id("tr", run_id)
    recorder = TraceRecorder(
        trace_id=trace_id, run_id=run_id, task_id=task.task_id, harness_sha=harness.sha
    )
    replaying = mode == "event_playback"
    gateway = ToolGateway(
        tools={} if replaying else adapter.tools(fixture_dir),
        recorder=recorder,
        budgets=harness.manifest.budgets,
        mode="replay" if replaying else "live",
        cassette=cassette,
    )
    status: RunStatus = "ok"
    output: AgentOutput | None = None
    error: str | None = None
    try:
        output = adapter.run(task, harness, gateway, recorder)
    except BudgetExceeded as exc:
        status, error = "budget_exceeded", str(exc)
    except ToolDenied as exc:
        status, error = "tool_denied", str(exc)
    except Exception as exc:  # an agent crash is a run outcome, not a harness crash
        status, error = "error", f"{type(exc).__name__}: {exc}"

    record = RunRecord(
        run_id=run_id,
        trace_id=trace_id,
        task_id=task.task_id,
        harness_sha=harness.sha,
        fixture_sha=fixture_sha,
        mode=mode,
        status=status,
        output=output,
        error=error,
        cost_units=round(gateway.cost_units, 6),
        latency_ms=round(gateway.latency_ms, 3),
        tool_calls=gateway.calls,
        live_tool_calls=gateway.live_calls,
    )
    snapshot = snapshot_harness(harness)
    write_json(directory / "run.json", record.model_dump())
    write_jsonl(directory / "spans.jsonl", [s.model_dump() for s in recorder.ordered()])
    write_jsonl(directory / "cassette.jsonl", [e.model_dump() for e in gateway.recorded])
    capsule = ReplayCapsule(
        capsule_id=short_id("rc", run_id),
        run_id=run_id,
        trace_id=trace_id,
        task_input=task,
        harness_sha=harness.sha,
        harness_snapshot=str(snapshot.relative_to(artifact_root())),
        fixture_id=fixture_id,
        fixture_sha=fixture_sha,
        cassette=f"runs/{run_id}/cassette.jsonl",
        events=f"runs/{run_id}/spans.jsonl",
        recorded_output=output,
        recorded_status=status,
        environment={
            "network": "disabled",
            "redaction_policy_version": REDACTION_POLICY_VERSION,
            "latency_and_cost": "simulated by fixture tools",
        },
    )
    write_json(directory / "capsule.json", capsule.model_dump())
    return record


def evaluate(
    harness: Harness, dataset: Dataset, tasks: list[Task] | None = None
) -> list[ScoredRun]:
    scored: list[ScoredRun] = []
    for task in tasks if tasks is not None else dataset.tasks:
        run = execute(task.to_input(), harness, dataset.fixture_dir, fixture_id=dataset.dataset_id)
        scored.append(ScoredRun(task=task, run=run, score=score_run(task, run)))
    return scored


def summarize(scored: list[ScoredRun]) -> dict[str, float]:
    n = max(1, len(scored))
    return {
        "n_tasks": len(scored),
        "success": round(sum(s.score.success for s in scored) / n, 4),
        "recall_at_5": round(sum(s.score.recall for s in scored) / n, 4),
        "mrr_at_5": round(sum(s.score.mrr for s in scored) / n, 4),
        "mean_cost_units": round(sum(s.run.cost_units for s in scored) / n, 4),
        "mean_latency_ms": round(sum(s.run.latency_ms for s in scored) / n, 3),
    }
