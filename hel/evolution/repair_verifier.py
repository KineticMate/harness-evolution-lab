"""Independent, reversible verifier for a narrow Product Search repair.

The verifier is deliberately separate from proposal generation.  It accepts only
one declarative policy file, evaluates parent and candidate in a private copy,
then restores the parent bytes and evaluates it again.  It never promotes a
candidate or changes either supplied harness.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.policies import CONSTRAINTS, RETRIEVAL, REWRITE
from hel.core.harness import Harness, HarnessError, load_harness
from hel.core.types import Budgets, Task, TaskInput
from hel.core.util import write_json
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway

_MAX_TOOL_CALLS = 4
_MAX_COST_UNITS = 10.0
_EDITABLE_POLICY_FILES = frozenset({CONSTRAINTS, REWRITE, RETRIEVAL})


def _validated_copy(harness: Harness) -> Harness:
    """Reload the source to refuse hand-built or symlink-bearing Harness objects."""

    loaded = load_harness(harness.root)
    if (
        loaded.sha != harness.sha
        or loaded.files != harness.files
        or loaded.manifest != harness.manifest
    ):
        raise ValueError("harness object does not match its on-disk snapshot")
    return loaded


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def _bytes(root: Path) -> dict[str, bytes]:
    if any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("isolated harness contains a symlink")
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _grade(task: Task, results: list[str]) -> tuple[int, int, set[str]]:
    """Independently grade ranked retrieval output from returned product IDs."""

    returned = set(results[:5])
    forbidden = returned.intersection(task.forbidden)
    hits = sum(bool(returned.intersection(group)) for group in task.relevant_groups)
    denominator = max(1, min(len(task.relevant_groups), 5))
    success = int(hits / denominator + 1e-9 >= task.pass_threshold and not forbidden)
    return success, len(forbidden), forbidden


def coverage_delta(task: Task, before_ids: list[str], after_ids: list[str]) -> dict[str, Any]:
    """Describe coverage lost by a candidate, independent of binary success.

    The verifier's release gate protects relevant *groups* that the parent
    already covered. ``lost_relevant`` is deliberately stricter telemetry. It
    records an individual known-good product removed even when another product
    in its group remains. Rankings are top-five surfaces, so only that prefix
    is part of the contract.
    """

    before = set(before_ids[:5])
    after = set(after_ids[:5])
    lost_groups = [
        index
        for index, group in enumerate(task.relevant_groups)
        if before.intersection(group) and not after.intersection(group)
    ]
    relevant = {product_id for group in task.relevant_groups for product_id in group}
    return {
        "lost_groups": lost_groups,
        "lost_relevant": sorted(before.intersection(relevant) - after),
        "new_empty": bool(before and not after),
    }


def _suite(
    harness: Harness,
    tasks: list[Task],
    catalog_dir: Path,
    label: str,
    attempts: list[int],
) -> tuple[dict[str, Any], int]:
    adapter = SearchAdapter()
    if errors := adapter.validate(harness):
        raise ValueError("invalid isolated harness: " + "; ".join(errors))
    rows: dict[str, Any] = {}
    total_calls = 0
    for task in tasks:
        recorder = TraceRecorder(
            trace_id=f"repair-{label}-{harness.sha[:12]}-{task.id}",
            run_id=f"repair-{label}-{harness.sha[:12]}-{task.id}",
            task_id=task.id,
            harness_sha=harness.sha,
        )
        gateway = ToolGateway(
            tools=adapter.tools(catalog_dir),
            recorder=recorder,
            budgets=Budgets(max_tool_calls=_MAX_TOOL_CALLS, max_cost_units=_MAX_COST_UNITS),
        )
        # Count the attempted agent execution before entering the agent. A
        # gateway only observes successful tool calls, so it cannot account for
        # an exception raised before the first call.
        attempts[0] += 1
        output = adapter.run(
            TaskInput(task_id=task.id, query=task.query), harness, gateway, recorder
        )
        success, forbidden_hits, forbidden_ids = _grade(task, list(output.results))
        rows[task.id] = {
            "output": output.model_dump(),
            "results": list(output.results),
            "success": success,
            "forbidden_hits": forbidden_hits,
            "forbidden_ids": sorted(forbidden_ids),
            "tool_calls": gateway.calls,
            "cost_units": round(gateway.cost_units, 6),
        }
        total_calls += gateway.calls
    return rows, total_calls


def _validate_inputs(
    parent: Harness,
    candidate: Harness,
    tasks: list[Task],
    catalog_dir: Path,
    edit_path: str,
) -> tuple[list[str], bool]:
    reasons: list[str] = []
    try:
        _validated_copy(parent)
    except (HarnessError, ValueError) as exc:
        return [f"invalid_parent:{exc}"], True
    try:
        _validated_copy(candidate)
    except (HarnessError, ValueError) as exc:
        return [f"invalid_candidate:{exc}"], False
    if parent.manifest.adapter != "search" or candidate.manifest.adapter != "search":
        reasons.append("repair verifier supports only the deterministic search adapter")
    if parent.manifest != candidate.manifest:
        reasons.append("candidate changed the immutable harness manifest")
    if set(parent.files) != set(candidate.files):
        reasons.append("candidate changed the harness file set")
    changed = sorted(
        rel
        for rel in set(parent.files).union(candidate.files)
        if parent.files.get(rel) != candidate.files.get(rel)
    )
    if edit_path not in _EDITABLE_POLICY_FILES:
        reasons.append(f"unsupported editable policy: {edit_path}")
    elif changed != [edit_path]:
        reasons.append(f"candidate may change only {edit_path}")
    if not tasks or len({task.id for task in tasks}) != len(tasks):
        reasons.append("tasks must be nonempty and have unique ids")
    if any(task.split != "dev" for task in tasks):
        reasons.append("repair verification accepts DEV tasks only")
    if any(task.checks or task.world for task in tasks):
        reasons.append("repair verification accepts ranked retrieval tasks only")
    if not catalog_dir.is_dir() or not (catalog_dir / "catalog.json").is_file():
        reasons.append("catalog directory is invalid")
    return reasons, False


def _comparison(
    parent_rows: dict[str, Any], candidate_rows: dict[str, Any], tasks: list[Task] | None = None
) -> dict[str, Any]:
    repaired = [
        key
        for key in parent_rows
        if not parent_rows[key]["success"] and candidate_rows[key]["success"]
    ]
    regressed = [
        key
        for key in parent_rows
        if parent_rows[key]["success"] and not candidate_rows[key]["success"]
    ]
    new_forbidden = [
        key
        for key in parent_rows
        if set(candidate_rows[key]["forbidden_ids"]) - set(parent_rows[key]["forbidden_ids"])
    ]
    new_forbidden_ids = sorted(
        {
            product_id
            for key in new_forbidden
            for product_id in set(candidate_rows[key]["forbidden_ids"])
            - set(parent_rows[key]["forbidden_ids"])
        }
    )
    overuse = [
        key
        for key in parent_rows
        if candidate_rows[key]["tool_calls"] > parent_rows[key]["tool_calls"]
    ]
    coverage = {
        key: coverage_delta(task, parent_rows[key]["results"], candidate_rows[key]["results"])
        for key, task in ((task.id, task) for task in tasks or [])
    }
    return {
        "parent_successes": sum(row["success"] for row in parent_rows.values()),
        "candidate_successes": sum(row["success"] for row in candidate_rows.values()),
        "repaired_task_ids": repaired,
        "regressed_task_ids": regressed,
        "new_forbidden_task_ids": new_forbidden,
        "new_forbidden_product_ids": new_forbidden_ids,
        "parent_tool_calls": sum(row["tool_calls"] for row in parent_rows.values()),
        "candidate_tool_calls": sum(row["tool_calls"] for row in candidate_rows.values()),
        "tool_overuse_task_ids": overuse,
        "lost_group_task_ids": sorted(
            key for key, delta in coverage.items() if delta["lost_groups"]
        ),
        "new_empty_task_ids": sorted(key for key, delta in coverage.items() if delta["new_empty"]),
        "lost_relevant_task_ids": sorted(
            key for key, delta in coverage.items() if delta["lost_relevant"]
        ),
        "coverage": coverage,
    }


def verify_repair(
    parent: Harness,
    candidate: Harness,
    tasks: list[Task],
    catalog_dir: Path,
    folder: Path,
    *,
    edit_path: str = CONSTRAINTS,
) -> dict[str, Any]:
    """Verify a one-file policy repair in a new isolated directory.

    ``folder`` must not exist.  A receipt is written there after the parent is
    restored.  Invalid inputs are rejected before staging any harness bytes.
    """

    if folder.exists() or folder.is_symlink():
        raise ValueError("verification folder must be a new non-symlink path")
    reasons, invalid_parent = _validate_inputs(parent, candidate, tasks, catalog_dir, edit_path)
    if invalid_parent or reasons:
        return {
            "schema": "repair-verifier-v1",
            "parent_sha": parent.sha,
            "candidate_sha": candidate.sha,
            "task_count": len(tasks),
            "accepted": False,
            "reasons": reasons,
            "paired": {},
            "calls": 0,
            "rollback": {
                "parent_sha": parent.sha,
                "restored_sha": None,
                "files_match": False,
                "outputs_match": False,
                "error": None,
            },
        }
    folder.mkdir(parents=True)
    active = folder / "active"
    active.mkdir()
    parent_rows: dict[str, Any] = {}
    candidate_rows: dict[str, Any] = {}
    rollback_rows: dict[str, Any] = {}
    attempts = [0]
    rollback_error: str | None = None
    restored_sha: str | None = None
    try:
        _write_files(active, parent.files)
        isolated_parent = load_harness(active)
        parent_rows, _ = _suite(isolated_parent, tasks, catalog_dir, "parent", attempts)
        if not reasons:
            _write_files(active, candidate.files)
            isolated_candidate = load_harness(active)
            candidate_rows, _ = _suite(
                isolated_candidate, tasks, catalog_dir, "candidate", attempts
            )
    except Exception as exc:  # A failed candidate must still restore the parent.
        reasons.append(f"execution_error:{type(exc).__name__}")
    finally:
        try:
            _write_files(active, parent.files)
            restored = load_harness(active)
            if (
                restored.sha != parent.sha
                or restored.files != parent.files
                or _bytes(active) != {rel: text.encode() for rel, text in parent.files.items()}
            ):
                raise ValueError("restored files do not match parent")
            restored_sha = restored.sha
            rollback_rows, _ = _suite(restored, tasks, catalog_dir, "rollback", attempts)
        except Exception as exc:  # pragma: no cover - exercised through hostile filesystem tests
            rollback_error = f"{type(exc).__name__}:{exc}"
            reasons.append("rollback_failed")

    rollback_same = bool(parent_rows) and parent_rows == rollback_rows
    if not rollback_same and rollback_error is None:
        reasons.append("rollback_output_mismatch")
    paired = (
        _comparison(parent_rows, candidate_rows, tasks) if parent_rows and candidate_rows else {}
    )
    if paired:
        if paired["candidate_successes"] <= paired["parent_successes"]:
            reasons.append("no_strict_success_gain")
        if paired["regressed_task_ids"]:
            reasons.append("task_regression")
        if paired["new_forbidden_task_ids"]:
            reasons.append("new_forbidden_hit")
        if paired["tool_overuse_task_ids"]:
            reasons.append("tool_call_overuse")
        if paired["lost_group_task_ids"]:
            reasons.append("relevant_group_lost")
        if paired["new_empty_task_ids"]:
            reasons.append("new_empty_results")
    else:
        reasons.append("candidate_not_evaluated")
    result: dict[str, Any] = {
        "schema": "repair-verifier-v1",
        "parent_sha": parent.sha,
        "candidate_sha": candidate.sha,
        "task_count": len(tasks),
        "accepted": not reasons and rollback_same,
        "reasons": reasons,
        "paired": paired,
        "calls": attempts[0],
        "rollback": {
            "parent_sha": parent.sha,
            "restored_sha": restored_sha,
            "files_match": rollback_error is None,
            "outputs_match": rollback_same,
            "error": rollback_error,
        },
    }
    write_json(folder / "receipt.json", result)
    return result
