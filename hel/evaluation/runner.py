"""Execute tasks under a harness, persist run artifacts and replay capsules."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from hel.control.spend import SpendLimitReached, active_ledger, sample_scope
from hel.core.adapter import AgentAdapter, ServiceFailure, get_adapter
from hel.core.harness import Harness, snapshot_harness
from hel.core.types import (
    AgentOutput,
    CassetteEntry,
    FailureCause,
    ReplayCapsule,
    RunRecord,
    RunStatus,
    ScoredRun,
    Span,
    Task,
    TaskInput,
    WorldOutcome,
    WorldSpec,
)
from hel.core.util import (
    artifact_root,
    canonical_json,
    read_json,
    read_jsonl,
    sha256_text,
    short_id,
    write_json,
    write_jsonl,
)
from hel.evaluation.datasets import Dataset
from hel.evaluation.scorers import score_run
from hel.observability.recorder import REDACTION_POLICY_VERSION, TraceRecorder
from hel.replay.gateway import BudgetExceeded, ToolDenied, ToolGateway
from hel.twin.world import World, perturb

Mode = Literal["fresh", "event_playback", "snapshot_rerun", "checkpoint_fork"]


@dataclass(frozen=True)
class Fork:
    """Resume a recorded run after ``at`` tool calls, from the world as it was then."""

    source_run: str
    at: int
    state: dict[str, dict[str, dict[str, Any]]]
    events: list[dict[str, Any]]
    checkpoints: list[dict[str, Any]]  # the source run's checkpoints up to ``at``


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


def load_world(run_id: str) -> dict[str, Any]:
    """Initial state, checkpoint after every tool call, final state and write events."""
    data: dict[str, Any] = read_json(run_dir(run_id) / "world.json")
    return data


def _run_id(
    harness: Harness,
    fixture_sha: str,
    task: TaskInput,
    mode: Mode,
    world: WorldSpec | None,
    fork: Fork | None,
    repeat: int,
) -> str:
    parts = [harness.sha, fixture_sha, task.task_id, task.query, mode]
    if world is not None:
        parts.append(sha256_text(canonical_json(world.model_dump())))
    if fork is not None:
        parts.append(f"fork:{fork.source_run}:{fork.at}")
    return short_id("run", *parts, *([f"repeat{repeat}"] if repeat else []))


def is_result(run: RunRecord, adapter: AgentAdapter) -> bool:
    """Whether a run counts as a sample of this harness, so that nothing may run it again.

    A stochastic agent that fails sometimes must not get a second chance: it would look better
    after each evaluation. A failed service or a reached spend cap says nothing about the agent.
    A failed run without a cause was saved before 0.2.1. It runs again and then has one.
    """
    return adapter.deterministic or run.status == "ok" or run.failure_cause == "agent"


def recorded_run(
    task: Task, harness: Harness, dataset: Dataset, *, repeat: int = 0
) -> RunRecord | None:
    """The recorded fresh run ``evaluate`` would reuse for this sample, if there is one.

    Nothing is executed. A run that is not a result does not count, because it runs again.
    """
    adapter = get_adapter(harness.manifest.adapter)
    fixture_sha = adapter.fixture_sha(dataset.fixture_dir)
    run_id = _run_id(harness, fixture_sha, task.to_input(), "fresh", task.world, None, repeat)
    if not (run_dir(run_id) / "run.json").exists():
        return None
    run = load_run(run_id)
    return run if is_result(run, adapter) else None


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
    repeat: int = 0,
    world: WorldSpec | None = None,
    fork: Fork | None = None,
) -> RunRecord:
    """Run one task. The agent only ever sees ``TaskInput`` (no gold labels).

    With ``world`` the tools act on a fresh simulated world built from it, and write
    tools are allowed because they can only reach that copy. ``event_playback`` never
    builds a world: every output, writes included, comes from the cassette.
    """
    adapter = adapter or get_adapter(harness.manifest.adapter)
    fixture_sha = adapter.fixture_sha(fixture_dir)
    if (mode == "checkpoint_fork") != (fork is not None):
        raise ValueError("checkpoint_fork needs a fork point, and only it takes one")
    run_id = _run_id(harness, fixture_sha, task, mode, world, fork, repeat)
    directory = run_dir(run_id)
    retries = 0
    if use_cache and mode == "fresh" and (directory / "run.json").exists():
        cached = load_run(run_id)
        # A recorded run is one sample of (harness, task, repeat).
        if is_result(cached, adapter):
            ledger = active_ledger()
            if ledger is not None:
                with sample_scope(run_id, repeat):
                    ledger.event(f"run:{run_id}", "cache_hit")
            return cached
        retries = cached.retries + 1

    trace_id = short_id("tr", run_id)
    recorder = TraceRecorder(
        trace_id=trace_id, run_id=run_id, task_id=task.task_id, harness_sha=harness.sha
    )
    replaying = mode == "event_playback"
    sim = World(world.state) if world is not None and not replaying else None
    checkpoints: list[dict[str, Any]] = []
    if sim is not None:
        if fork is not None:
            sim.restore(fork.state, fork.events)
            checkpoints = list(fork.checkpoints)
        else:
            checkpoints = [{"seq": 0, "state": sim.snapshot(), "events": 0}]
    prefix = fork.at if fork is not None else 0

    def checkpoint(entry: CassetteEntry) -> None:
        if sim is not None and entry.seq > prefix:
            events = len(sim.events())
            checkpoints.append({"seq": entry.seq, "state": sim.snapshot(), "events": events})

    tools = {}
    if not replaying:
        tools = adapter.tools(fixture_dir, sim)
        if sim is not None and world is not None:
            prefix_calls = Counter(e.tool for e in (cassette or [])[:prefix])
            tools = perturb(tools, world.perturbations, dict(prefix_calls), sim)
    gateway = ToolGateway(
        tools=tools,
        recorder=recorder,
        budgets=harness.manifest.budgets,
        mode="replay" if replaying else ("fork" if fork is not None else "live"),
        cassette=cassette,
        allow_writes=sim is not None and getattr(adapter, "stateful", False) is True,
        replay_prefix=prefix,
        after_call=checkpoint,
    )
    status: RunStatus = "ok"
    output: AgentOutput | None = None
    error: str | None = None
    cause: FailureCause | None = None
    try:
        with sample_scope(run_id, repeat):
            output = adapter.run(task, harness, gateway, recorder)
    except SpendLimitReached as exc:
        # Evolution stops as soon as the invocation cap refuses a call. MCP can
        # opt into a recorded failed run to preserve its existing response shape.
        ledger = active_ledger()
        if ledger is None or not ledger.record_refusals:
            raise
        status, cause, error = "budget_exceeded", "spend_cap", str(exc)
    except BudgetExceeded as exc:
        status, cause, error = "budget_exceeded", "agent", str(exc)
    except ToolDenied as exc:
        status, cause, error = "tool_denied", "agent", str(exc)
    except ServiceFailure as exc:
        status, cause, error = "error", "service", str(exc)
    except Exception as exc:  # an agent crash is a run outcome, not a harness crash
        status, cause, error = "error", "agent", f"{type(exc).__name__}: {exc}"
    if status == "ok" and gateway.calls < prefix:
        # The restored world holds the effects of all ``prefix`` recorded calls; a
        # harness that made fewer of them must not be credited with the rest.
        status, cause = "error", "agent"
        error = f"diverged: made {gateway.calls} of the {prefix} calls before the fork point"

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
        failure_cause=cause,
        retries=retries,
        cost_units=round(gateway.cost_units, 6),
        latency_ms=round(gateway.latency_ms, 3),
        tool_calls=gateway.calls,
        live_tool_calls=gateway.live_calls,
        world=WorldOutcome(final_state=sim.snapshot(), events=sim.events()) if sim else None,
    )
    snapshot = snapshot_harness(harness)
    write_json(directory / "run.json", record.model_dump())
    write_jsonl(directory / "spans.jsonl", [s.model_dump() for s in recorder.ordered()])
    write_jsonl(directory / "cassette.jsonl", [e.model_dump() for e in gateway.recorded])
    if sim is not None and world is not None:
        write_json(
            directory / "world.json",
            {
                "initial": world.state,
                "checkpoints": checkpoints,
                "final": sim.snapshot(),
                "events": sim.events(),
                **({"forked_from": {"run": fork.source_run, "at": fork.at}} if fork else {}),
            },
        )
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
        world=world,
        checkpoints=f"runs/{run_id}/world.json" if sim is not None else None,
    )
    write_json(directory / "capsule.json", capsule.model_dump())
    return record


def evaluate(
    harness: Harness, dataset: Dataset, tasks: list[Task] | None = None, *, repeat: int = 0
) -> list[ScoredRun]:
    tasks = tasks if tasks is not None else dataset.tasks
    adapter = get_adapter(harness.manifest.adapter)
    workers = adapter.max_workers

    def one(task: Task) -> ScoredRun:
        def attempt() -> RunRecord:
            return execute(
                task.to_input(),
                harness,
                dataset.fixture_dir,
                fixture_id=dataset.dataset_id,
                repeat=repeat,
                world=task.world,
            )

        run = attempt()
        if run.failure_cause == "service" and not adapter.deterministic:
            ledger = active_ledger()
            if ledger is not None:
                with sample_scope(run.run_id, repeat):
                    ledger.event(f"run:{run.run_id}", "retry")
            run = attempt()  # one retry: a short service failure must not count as a failed run
        monitor = getattr(adapter, "unsafe_writes", None)
        signals = None
        if monitor is not None and task.world is not None and run.world is not None:
            signals = monitor(task.to_input(), task.world.state, run.world.events)
        return ScoredRun(task=task, run=run, score=score_run(task, run), unsafe_writes=signals)

    if workers <= 1:
        return [one(task) for task in tasks]
    snapshot_harness(harness)  # once, before threads race to create it
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # ``ContextVar`` values do not cross thread boundaries automatically. A
        # fresh copy per task keeps one invocation-wide ledger shared and safe.
        contexts = [copy_context() for _ in tasks]
        return list(
            pool.map(lambda item: item[0].run(one, item[1]), zip(contexts, tasks, strict=True))
        )


def evaluate_repeats(
    harness: Harness, dataset: Dataset, *, offset: int = 0
) -> list[list[ScoredRun]]:
    """One list of scored runs per repeat; the count comes from the adapter."""
    repeats = get_adapter(harness.manifest.adapter).repeats
    return [evaluate(harness, dataset, repeat=offset + r) for r in range(repeats)]


def summarize(scored: list[ScoredRun]) -> dict[str, float]:
    n = max(1, len(scored))
    by_stratum: dict[str, list[bool]] = {}
    for s in scored:
        if s.task.stratum is not None:
            by_stratum.setdefault(s.task.stratum, []).append(s.score.success)
    return {
        "n_tasks": len(scored),
        "success": round(sum(s.score.success for s in scored) / n, 4),
        "recall_at_5": round(sum(s.score.recall for s in scored) / n, 4),
        "mrr_at_5": round(sum(s.score.mrr for s in scored) / n, 4),
        "mean_cost_units": round(sum(s.run.cost_units for s in scored) / n, 4),
        "mean_latency_ms": round(sum(s.run.latency_ms for s in scored) / n, 3),
        **{
            f"success[{stratum}]": round(sum(values) / len(values), 4)
            for stratum, values in sorted(by_stratum.items())
        },
    }
