"""Incremental in-memory evaluator for P14.2c.

Each candidate owns its own cache.  A task is executed at most once for that
candidate, while a later request can complete the block and construct the
same diagnostic pack as P14.2b without replaying earlier tasks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import Harness
from hel.core.types import Budgets, EvidencePack, RunRecord, ScoredRun, Task, TaskInput
from hel.core.util import canonical_json, sha256_text
from hel.evaluation.runner import summarize
from hel.evaluation.scorers import score_run
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway
from scripts.p14b_eval import _evidence


@dataclass
class Cache:
    """Private execution state for exactly one candidate harness."""

    scored: dict[str, ScoredRun] = field(default_factory=dict)
    spans: dict[str, list[Any]] = field(default_factory=dict)


def execute(
    harness: Harness,
    tasks: list[Task],
    catalog_dir: Path,
    cache: Cache,
    task_ids: list[str],
) -> tuple[dict[str, Any], EvidencePack | None, int]:
    """Run missing requested tasks and return the complete cached receipt.

    ``new_calls`` is the logical number of task executions attributable to the
    request.  It excludes cached rows and is the only value used for P14.2c
    savings accounting.
    """
    by_id = {task.id: task for task in tasks}
    if not task_ids or len(task_ids) != len(set(task_ids)) or set(task_ids) - set(by_id):
        raise ValueError("P14.2c requested an invalid task scope")
    if any(task.split != "dev" for task in tasks):
        raise ValueError("P14.2c accepts DEV tasks only")
    adapter = SearchAdapter()
    if errors := adapter.validate(harness):
        raise ValueError("invalid harness: " + "; ".join(errors))
    new_calls = 0
    for task_id in task_ids:
        if task_id in cache.scored:
            continue
        task = by_id[task_id]
        recorder = TraceRecorder(
            trace_id=f"p14c-{harness.sha[:12]}-{task.id}",
            run_id=f"p14c-{harness.sha[:12]}-{task.id}",
            task_id=task.id,
            harness_sha=harness.sha,
        )
        gateway = ToolGateway(
            tools=adapter.tools(catalog_dir),
            recorder=recorder,
            budgets=Budgets(max_tool_calls=4, max_cost_units=10.0),
        )
        output = adapter.run(
            TaskInput(task_id=task.id, query=task.query), harness, gateway, recorder
        )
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
        cache.scored[task_id] = ScoredRun(task=task, run=run, score=score_run(task, run))
        cache.spans[task_id] = recorder.ordered()
        new_calls += 1
    # Preserve the frozen dataset order. It controls representative diagnostic
    # samples and must match a single full-block P14.2b evaluation.
    items = [cache.scored[task.id] for task in tasks if task.id in cache.scored]
    rankings = {item.task.id: list(item.run.output.results) for item in items if item.run.output}
    result: dict[str, Any] = {
        "scores": {item.task.id: int(item.score.success) for item in items},
        "calls": sum(item.run.tool_calls for item in items),
        "cost_units": round(sum(item.run.cost_units for item in items), 6),
        "forbidden_hits": sum(item.score.forbidden_hits for item in items),
        "rankings": rankings,
        "rankings_sha256": sha256_text(canonical_json(rankings)),
        "metrics": summarize(items),
    }
    full = set(cache.scored) == set(by_id)
    evidence = _evidence(harness, items, cache.spans, catalog_dir, adapter) if full else None
    return result, evidence, new_calls
