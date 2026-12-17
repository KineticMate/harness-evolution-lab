"""In-memory DEV evaluator for the independent P14.2b search study.

This module owns scores and diagnostic evidence. Controllers receive only the
explicit data returned by the coordinator, never a filesystem-backed run or
an implicit split.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import Harness
from hel.core.types import (
    Budgets,
    EvidencePack,
    FailureCluster,
    RunRecord,
    ScoredRun,
    Task,
    TaskInput,
)
from hel.core.util import canonical_json, sha256_text, short_id
from hel.evaluation.runner import summarize
from hel.evaluation.scorers import score_run
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway

_SEVERITY = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_MAX_EXAMPLES = 6


def evaluate(
    harness: Harness, tasks: list[Task], catalog_dir: Path, *, feedback: bool
) -> tuple[dict[str, Any], EvidencePack | None]:
    """Evaluate one legal harness on supplied public DEV tasks.

    The implementation deliberately does not load a dataset, persist traces or
    accept a split name. Any failure makes the whole candidate inadmissible.
    """
    if not tasks or any(task.split != "dev" for task in tasks):
        raise ValueError("P14.2b evaluator accepts a nonempty DEV task list only")
    if len({task.id for task in tasks}) != len(tasks):
        raise ValueError("P14.2b task IDs must be unique")
    if not catalog_dir.is_dir() or not (catalog_dir / "catalog.json").is_file():
        raise ValueError("P14.2b requires a catalog directory")

    adapter = SearchAdapter()
    errors = adapter.validate(harness)
    if errors:
        raise ValueError("invalid harness: " + "; ".join(errors))

    scored: list[ScoredRun] = []
    spans_by_task = {}
    rankings: dict[str, list[str]] = {}
    calls = 0
    cost_units = 0.0
    for task in tasks:
        recorder = TraceRecorder(
            trace_id=f"p14b-{harness.sha[:12]}-{task.id}",
            run_id=f"p14b-{harness.sha[:12]}-{task.id}",
            task_id=task.id,
            harness_sha=harness.sha,
        )
        gateway = ToolGateway(
            tools=adapter.tools(catalog_dir),
            recorder=recorder,
            budgets=Budgets(max_tool_calls=4, max_cost_units=10.0),
        )
        try:
            output = adapter.run(
                TaskInput(task_id=task.id, query=task.query), harness, gateway, recorder
            )
        except Exception as exc:
            raise RuntimeError(
                f"P14.2b execution failed for {task.id}: {type(exc).__name__}"
            ) from exc
        run = RunRecord(
            run_id=recorder.run_id,
            trace_id=recorder.trace_id,
            task_id=task.id,
            harness_sha=harness.sha,
            fixture_sha=adapter.fixture_sha(catalog_dir),
            mode="offline",
            status="ok",
            output=output,
            cost_units=gateway.cost_units,
            latency_ms=gateway.latency_ms,
            tool_calls=gateway.calls,
            live_tool_calls=gateway.live_calls,
        )
        scored.append(ScoredRun(task=task, run=run, score=score_run(task, run)))
        spans_by_task[task.id] = recorder.ordered()
        rankings[task.id] = list(output.results)
        calls += gateway.calls
        cost_units += gateway.cost_units

    result: dict[str, Any] = {
        "scores": {item.task.id: int(item.score.success) for item in scored},
        "calls": calls,
        "cost_units": round(cost_units, 6),
        "forbidden_hits": sum(item.score.forbidden_hits for item in scored),
        "rankings": rankings,
        "rankings_sha256": sha256_text(canonical_json(rankings)),
        "metrics": summarize(scored),
    }
    evidence = _evidence(harness, scored, spans_by_task, catalog_dir, adapter) if feedback else None
    return result, evidence


def _evidence(
    harness: Harness,
    scored: list[ScoredRun],
    spans_by_task: dict[str, list[Any]],
    catalog_dir: Path,
    adapter: SearchAdapter,
) -> EvidencePack:
    failures = [
        failure
        for item in scored
        if (failure := adapter.diagnose(item, spans_by_task[item.task.id], catalog_dir)) is not None
    ]
    grouped: dict[str, list[Any]] = defaultdict(list)
    for failure in failures:
        grouped[failure.category].append(failure)
    clusters = []
    for category, items in sorted(grouped.items(), key=lambda row: (-len(row[1]), row[0])):
        selected = []
        families = set()
        for item in items:
            if item.family_id not in families:
                families.add(item.family_id)
                selected.append(item)
        selected.extend(item for item in items if item not in selected)
        selected = selected[:_MAX_EXAMPLES]
        clusters.append(
            FailureCluster(
                cluster_id=short_id("fc", harness.sha, category, n=8),
                category=category,
                count=len(items),
                sample_size=len(scored),
                severity=max((item.severity for item in items), key=_SEVERITY.__getitem__),
                trace_ids=[item.trace_id for item in selected],
                observed_pattern=items[0].summary,
                linked_artifacts=adapter.artifact_hints().get(category, []),
                examples=[{"trace_id": item.trace_id, **item.evidence} for item in selected],
            )
        )
    return EvidencePack(
        harness_sha=harness.sha,
        dataset={"split": "dev", "n_tasks": len(scored), "in_memory": True},
        baseline_metrics=summarize(scored),
        clusters=clusters,
        constraints={
            "allowed_mutations": harness.manifest.allowed_mutations,
            "max_changed_files": harness.manifest.max_changed_files,
            "max_patch_lines": harness.manifest.max_patch_lines,
        },
    )
