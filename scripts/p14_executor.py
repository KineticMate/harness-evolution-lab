"""Public, deterministic executor used by the P14.2 offline adapters.

This module deliberately accepts only a prepared workspace.  It reads no task
labels and it never writes to the workspace.  The caller owns staging and the
common evaluator owns scoring.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import load_harness
from hel.core.types import Budgets, TaskInput
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway
from hel.studies.gear_comparison import tree_sha256

Stage = Literal["baseline", "candidate"]
_OPERATOR = "policies/constraints.yaml:negation_handling:off->filter"


def _workspace(root: Path) -> tuple[Path, Path]:
    root = root.resolve()
    harness = root / "harness"
    catalog = root / "datasets" / "search-v1"
    if not harness.is_dir() or not (catalog / "catalog.json").is_file():
        raise ValueError("P14 workspace requires harness and public catalog")
    if any(path.is_symlink() for path in (*harness.rglob("*"), *catalog.rglob("*"))):
        raise ValueError("P14 workspace cannot contain symlinks")
    return harness, catalog


def materialize(stage: Stage, root: Path) -> Path:
    """Return the pre-staged harness directory for a fixed declared stage.

    Staging is intentionally external.  A candidate directory must already
    contain precisely the single permitted declarative change.
    """
    if stage not in ("baseline", "candidate"):
        raise ValueError("Unknown P14 stage")
    baseline, _ = _workspace(root)
    candidate = root.resolve() / "candidate"
    chosen = baseline if stage == "baseline" else candidate
    if stage == "candidate" and not candidate.is_dir():
        raise ValueError("P14 candidate harness is not staged")
    if stage == "candidate":
        _check_candidate(baseline, candidate)
    return chosen


def _check_candidate(baseline: Path, candidate: Path) -> None:
    original = load_harness(baseline)
    changed = load_harness(candidate)
    changed_files = {
        path
        for path in set(original.files) | set(changed.files)
        if original.files.get(path) != changed.files.get(path)
    }
    if changed_files != {"policies/constraints.yaml"}:
        raise ValueError("P14 candidate changes an unapproved file")
    before = yaml.safe_load(original.read("policies/constraints.yaml"))
    after = yaml.safe_load(changed.read("policies/constraints.yaml"))
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("P14 constraint policy is invalid")
    before = dict(before)
    after = dict(after)
    if before.get("negation_handling") != "off" or after.get("negation_handling") != "filter":
        raise ValueError("P14 candidate does not apply the declared operator")
    before["negation_handling"] = "filter"
    if before != after:
        raise ValueError("P14 candidate has changes outside the declared operator")


def execute(stage: Stage, inputs: list[dict[str, str]], root: Path) -> dict[str, Any]:
    """Execute real HEL search over redacted inputs without evaluating outcomes."""
    if not inputs or len({row.get("task_id") for row in inputs}) != len(inputs):
        raise ValueError("P14 execution needs unique task IDs")
    if any(set(row) != {"task_id", "query"} or not all(row.values()) for row in inputs):
        raise ValueError("P14 executor accepts only redacted task inputs")
    harness_dir = materialize(stage, root)
    harness = load_harness(harness_dir)
    _, catalog = _workspace(root)
    adapter = SearchAdapter()
    rows: list[dict[str, Any]] = []
    calls = 0
    cost = 0.0
    harness_digest = tree_sha256(harness_dir)
    for row in inputs:
        task = TaskInput(task_id=row["task_id"], query=row["query"])
        recorder = TraceRecorder(
            trace_id=f"p14-{stage}-{task.task_id}",
            run_id=f"p14-{stage}-{task.task_id}",
            task_id=task.task_id,
            harness_sha=harness.sha,
        )
        gateway = ToolGateway(
            tools=adapter.tools(catalog),
            recorder=recorder,
            budgets=Budgets(max_tool_calls=4, max_cost_units=10.0),
        )
        try:
            output = adapter.run(task, harness, gateway, recorder)
            status, results = "ok", output.results
        except Exception:
            status, results = "failed", []
        calls += gateway.calls
        cost += gateway.cost_units
        rows.append(
            {
                "task_id": task.task_id,
                "harness_sha256": harness_digest,
                "status": status,
                "results": results,
            }
        )
    return {
        "harness_sha256": harness_digest,
        "rows": rows,
        "tool_calls": calls,
        "cost_units": round(cost, 6),
        "operator": _OPERATOR if stage == "candidate" else None,
    }
