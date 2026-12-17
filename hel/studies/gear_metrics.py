"""Fail-closed metrics for the frozen P14 offline parity exercise.

This module accepts only common-evaluator output.  It deliberately has no
runner, engine import, storage, network, or promotion capability.
"""

from __future__ import annotations

import random
import re
from collections import defaultdict
from math import isfinite
from typing import Any

from hel.core.types import Task

_ENGINES = frozenset({"hel", "gear"})
_SEEDS = frozenset({11, 29})
_STAGES = frozenset({"baseline", "candidate"})
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_BLOCK_KEYS = frozenset(
    {
        "engine",
        "seed",
        "stage",
        "harness_sha256",
        "rows",
        "tool_calls",
        "cost_units",
        "wall_seconds",
        "rankings_sha256",
    }
)
_ROW_KEYS = frozenset({"task_id", "harness_sha256", "status", "success", "forbidden_hits"})
_SAMPLES = 10_000
_SEED = 1729


def check_pair(left: dict[str, Any], right: dict[str, Any], tasks: list[Task]) -> None:
    """Reject blocks that cannot be compared before another stage is admitted."""
    expected = _tasks(tasks)
    _validate_block(left, expected)
    _validate_block(right, expected)
    if left["engine"] == right["engine"]:
        raise ValueError("pair needs one HEL and one GEAR block")
    for key in ("seed", "stage", "harness_sha256"):
        if left[key] != right[key]:
            raise ValueError(f"pair has mismatched {key}")
    if left["cost_units"] != right["cost_units"]:
        raise ValueError("pair has mismatched synthetic cost units")
    if left["tool_calls"] != right["tool_calls"]:
        raise ValueError("pair has mismatched tool calls")
    if _row_ids(left) != _row_ids(right):
        raise ValueError("pair has mismatched task exposure")


def summarize(blocks: list[dict[str, Any]], tasks: list[Task]) -> dict[str, Any]:
    """Summarize exactly the eight preregistered P14 offline blocks.

    Family means are the unit of inference.  All reported intervals are
    percentile bootstrap intervals over families, with the frozen seed and
    sample count.  This preflight always returns ``NO_WINNER``.
    """
    expected = _tasks(tasks)
    if len(blocks) != 8:
        raise ValueError("P14 needs exactly eight blocks")
    by_key: dict[tuple[str, int, str], dict[str, Any]] = {}
    for block in blocks:
        _validate_block(block, expected)
        key = (block["engine"], block["seed"], block["stage"])
        if key in by_key:
            raise ValueError("duplicate P14 block")
        by_key[key] = block
    required = {
        (engine, seed, stage) for engine in _ENGINES for seed in _SEEDS for stage in _STAGES
    }
    if set(by_key) != required:
        raise ValueError("missing or unexpected P14 block")
    for seed in sorted(_SEEDS):
        for stage in sorted(_STAGES):
            check_pair(by_key[("hel", seed, stage)], by_key[("gear", seed, stage)], tasks)

    engines = {engine: _engine_metrics(engine, by_key, expected) for engine in sorted(_ENGINES)}
    paired = {stage: _paired_engine_metrics(stage, by_key, expected) for stage in sorted(_STAGES)}
    totals = {engine: _totals(engine, by_key) for engine in sorted(_ENGINES)}
    return {
        "schema": "p14-offline-metrics-v1",
        "mode": "offline_parity",
        "task_count": len(expected),
        "family_count": len({task.family_id for task in expected.values()}),
        "exposure_parity": "passed",
        "bootstrap": {"confidence_level": 0.95, "samples": _SAMPLES, "seed": _SEED},
        "engines": engines,
        "paired_engine_hel_minus_gear": paired,
        "totals": totals,
        "verdict": "NO_WINNER",
    }


def _tasks(tasks: list[Task]) -> dict[str, Task]:
    if not tasks or any(task.split != "dev" for task in tasks):
        raise ValueError("P14 accepts public DEV tasks only")
    expected = {task.id: task for task in tasks}
    if len(expected) != len(tasks):
        raise ValueError("P14 task IDs must be unique")
    return expected


def _validate_block(block: dict[str, Any], expected: dict[str, Task]) -> None:
    if not isinstance(block, dict) or set(block) != _BLOCK_KEYS:
        raise ValueError("invalid P14 block fields")
    if (
        block["engine"] not in _ENGINES
        or block["seed"] not in _SEEDS
        or block["stage"] not in _STAGES
    ):
        raise ValueError("invalid P14 engine, seed or stage")
    if not _digest(block["harness_sha256"]) or not _digest(block["rankings_sha256"]):
        raise ValueError("P14 block needs immutable digests")
    if type(block["tool_calls"]) is not int or block["tool_calls"] < 0:
        raise ValueError("P14 tool calls must be non-negative integers")
    for key in ("cost_units", "wall_seconds"):
        value = block[key]
        if not _finite(value) or value < 0:
            raise ValueError(f"P14 {key} must be finite and non-negative")
    rows = block["rows"]
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("P14 block has incomplete task exposure")
    observed: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != _ROW_KEYS:
            raise ValueError("invalid common-evaluator row")
        task_id = row["task_id"]
        if not isinstance(task_id, str) or task_id in observed or task_id not in expected:
            raise ValueError("P14 block has invalid task exposure")
        observed.add(task_id)
        if row["harness_sha256"] != block["harness_sha256"]:
            raise ValueError("row and block harness digest differ")
        if row["status"] not in {"ok", "failed"} or type(row["success"]) is not bool:
            raise ValueError("invalid common-evaluator status")
        if type(row["forbidden_hits"]) is not int or row["forbidden_hits"] < 0:
            raise ValueError("invalid forbidden-hit count")
    if observed != set(expected):
        raise ValueError("P14 block has mismatched task exposure")


def _engine_metrics(
    engine: str, blocks: dict[tuple[str, int, str], dict[str, Any]], tasks: dict[str, Task]
) -> dict[str, Any]:
    baseline = _family_success(engine, "baseline", blocks, tasks)
    candidate = _family_success(engine, "candidate", blocks, tasks)
    deltas = {family: candidate[family] - baseline[family] for family in baseline}
    return {
        "baseline_success": _mean(list(baseline.values())),
        "candidate_success": _mean(list(candidate.values())),
        "candidate_minus_baseline": _interval(deltas),
        "protected_regressions": _protected_regressions(engine, blocks, tasks),
        # Search forbidden hits are relevance penalties, not safety violations.
        # Keep the stage totals visible and count only candidate additions as failures.
        "absolute_forbidden_hits": {
            stage: _absolute_forbidden_hits(engine, stage, blocks) for stage in sorted(_STAGES)
        },
        "safety_failures": _new_forbidden_hits(engine, blocks, tasks),
    }


def _paired_engine_metrics(
    stage: str, blocks: dict[tuple[str, int, str], dict[str, Any]], tasks: dict[str, Task]
) -> dict[str, Any]:
    hel = _family_success("hel", stage, blocks, tasks)
    gear = _family_success("gear", stage, blocks, tasks)
    return _interval({family: hel[family] - gear[family] for family in hel})


def _family_success(
    engine: str,
    stage: str,
    blocks: dict[tuple[str, int, str], dict[str, Any]],
    tasks: dict[str, Task],
) -> dict[str, float]:
    observations: dict[str, list[bool]] = defaultdict(list)
    for seed in _SEEDS:
        for row in blocks[(engine, seed, stage)]["rows"]:
            observations[row["task_id"]].append(row["success"])
    by_family: dict[str, list[float]] = defaultdict(list)
    for task_id, task in tasks.items():
        values = observations[task_id]
        if len(values) != len(_SEEDS):
            raise ValueError("unmatched seed exposure")
        by_family[task.family_id].append(_mean([float(value) for value in values]))
    return {family: _mean(values) for family, values in by_family.items()}


def _protected_regressions(
    engine: str, blocks: dict[tuple[str, int, str], dict[str, Any]], tasks: dict[str, Task]
) -> int:
    count = 0
    for task in tasks.values():
        if not task.critical:
            continue
        baseline = [_row(blocks[(engine, seed, "baseline")], task.id)["success"] for seed in _SEEDS]
        candidate = [
            _row(blocks[(engine, seed, "candidate")], task.id)["success"] for seed in _SEEDS
        ]
        count += int(any(baseline) and not all(candidate))
    return count


def _absolute_forbidden_hits(
    engine: str, stage: str, blocks: dict[tuple[str, int, str], dict[str, Any]]
) -> int:
    return sum(
        row["forbidden_hits"] for seed in _SEEDS for row in blocks[(engine, seed, stage)]["rows"]
    )


def _new_forbidden_hits(
    engine: str,
    blocks: dict[tuple[str, int, str], dict[str, Any]],
    tasks: dict[str, Task],
) -> int:
    """Count only candidate forbidden hits beyond each task's own baseline."""
    return sum(
        max(
            0,
            _row(blocks[(engine, seed, "candidate")], task.id)["forbidden_hits"]
            - _row(blocks[(engine, seed, "baseline")], task.id)["forbidden_hits"],
        )
        for seed in _SEEDS
        for task in tasks.values()
    )


def _totals(
    engine: str, blocks: dict[tuple[str, int, str], dict[str, Any]]
) -> dict[str, int | float]:
    selected = [blocks[(engine, seed, stage)] for seed in _SEEDS for stage in _STAGES]
    return {
        "blocks": len(selected),
        "tool_calls": sum(block["tool_calls"] for block in selected),
        "cost_units": sum(block["cost_units"] for block in selected),
        "wall_seconds": round(sum(block["wall_seconds"] for block in selected), 9),
    }


def _row(block: dict[str, Any], task_id: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = block["rows"]
    return next(row for row in rows if row["task_id"] == task_id)


def _interval(deltas: dict[str, float]) -> dict[str, float]:
    values = list(deltas.values())
    if not values:
        raise ValueError("no task families for P14 interval")
    rng = random.Random(_SEED)
    estimates = []
    for _ in range(_SAMPLES):
        estimates.append(_mean([values[rng.randrange(len(values))] for _ in values]))
    estimates.sort()
    return {
        "mean_pp": round(_mean(values) * 100, 9),
        "lower_pp": round(estimates[int(0.025 * _SAMPLES)] * 100, 9),
        "upper_pp": round(estimates[int(0.975 * _SAMPLES)] * 100, 9),
    }


def _row_ids(block: dict[str, Any]) -> set[str]:
    return {row["task_id"] for row in block["rows"]}


def _digest(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _finite(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)


def _mean(values: list[float]) -> float:
    # Match the archived left-to-right IEEE 754 additions on Python 3.12+.
    total = 0.0
    for value in values:
        total += value
    return total / len(values)
