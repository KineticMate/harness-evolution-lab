"""Fail-closed metrics for P14.2b independent offline evolution."""

from __future__ import annotations

import random
from collections import defaultdict
from math import isfinite
from typing import Any

from hel.core.types import Task

_ENGINES = ("gear", "hel", "random")
_SEEDS = (11, 29, 47, 71, 97)
_GENERATIONS = tuple(range(6))
_SAMPLES = 10_000
_BOOTSTRAP_SEED = 1729
_RESULT_REQUIRED = frozenset({"scores", "rankings", "rankings_sha256", "calls", "cost_units"})


def summarize(rows: list[dict[str, Any]], train: list[Task], fresh: list[Task]) -> dict[str, Any]:
    """Summarize exactly 3 arms × 5 seeds × six generations.

    ``train`` is the public DEV set used for feedback. ``fresh`` is a fixed,
    independently constructed public challenge and never feeds controllers.
    """
    train_by_id = _tasks(train, split="dev", expected_count=117, expected_families=39)
    fresh_by_id = _tasks(fresh, split="dev", expected_count=50, expected_families=25)
    expected = {
        (engine, seed, generation)
        for engine in _ENGINES
        for seed in _SEEDS
        for generation in _GENERATIONS
    }
    if len(rows) != len(expected):
        raise ValueError("P14.2b needs exactly 90 generation rows")
    indexed: dict[tuple[str, int, int], dict[str, Any]] = {}
    for row in rows:
        if set(row) != {"engine", "seed", "generation", "dev", "fresh"}:
            raise ValueError("invalid P14.2b generation row fields")
        key = (row["engine"], row["seed"], row["generation"])
        if key in indexed or key not in expected:
            raise ValueError("duplicate or unexpected P14.2b generation row")
        _result(row["dev"], train_by_id)
        _result(row["fresh"], fresh_by_id)
        indexed[key] = row
    if set(indexed) != expected:
        raise ValueError("P14.2b has missing generation rows")
    _baseline_parity(indexed, "dev", train_by_id)
    _baseline_parity(indexed, "fresh", fresh_by_id)

    generations = {
        engine: {
            str(generation): {
                split: _generation(indexed, engine, generation, split, tasks)
                for split, tasks in (("dev", train_by_id), ("fresh", fresh_by_id))
            }
            for generation in _GENERATIONS
        }
        for engine in _ENGINES
    }
    comparisons = {
        split: {
            f"{left}_minus_{right}": _comparison(indexed, left, right, split, tasks)
            for left, right in (("hel", "gear"), ("hel", "random"), ("gear", "random"))
        }
        for split, tasks in (("dev", train_by_id), ("fresh", fresh_by_id))
    }
    return {
        "schema": "p14b-metrics-v1",
        "seeds": list(_SEEDS),
        "generations": list(_GENERATIONS),
        "task_sets": {
            "dev": {"tasks": len(train_by_id), "families": 39},
            "fresh": {"tasks": len(fresh_by_id), "families": 25},
        },
        "per_generation": generations,
        "g5_paired_differences": comparisons,
    }


def _tasks(
    tasks: list[Task], *, split: str, expected_count: int, expected_families: int
) -> dict[str, Task]:
    if len(tasks) != expected_count or any(task.split != split for task in tasks):
        raise ValueError(f"P14.2b requires {expected_count} {split} tasks")
    by_id = {task.id: task for task in tasks}
    if len(by_id) != len(tasks) or len({task.family_id for task in tasks}) != expected_families:
        raise ValueError("P14.2b task IDs or families are invalid")
    return by_id


def _result(value: Any, tasks: dict[str, Task]) -> None:
    if not isinstance(value, dict) or not _RESULT_REQUIRED.issubset(value):
        raise ValueError("invalid evaluator result")
    scores, rankings = value["scores"], value["rankings"]
    if not isinstance(scores, dict) or set(scores) != set(tasks):
        raise ValueError("evaluator scores have incomplete exposure")
    if not isinstance(rankings, dict) or set(rankings) != set(tasks):
        raise ValueError("evaluator rankings have incomplete exposure")
    if any(type(score) is not int or score not in (0, 1) for score in scores.values()):
        raise ValueError("evaluator scores must be binary integers")
    if any(
        not isinstance(ranking, list)
        or len(ranking) > 5
        or len(set(ranking)) != len(ranking)
        or any(not isinstance(item, str) for item in ranking)
        for ranking in rankings.values()
    ):
        raise ValueError("evaluator rankings are malformed")
    if type(value["calls"]) is not int or value["calls"] < 0:
        raise ValueError("evaluator calls are invalid")
    if not _finite(value["cost_units"]) or value["cost_units"] < 0:
        raise ValueError("evaluator cost units are invalid")
    if not isinstance(value["rankings_sha256"], str) or len(value["rankings_sha256"]) != 64:
        raise ValueError("evaluator ranking receipt is invalid")


def _baseline_parity(
    rows: dict[tuple[str, int, int], dict[str, Any]], split: str, tasks: dict[str, Task]
) -> None:
    for seed in _SEEDS:
        baseline = rows[(_ENGINES[0], seed, 0)][split]
        for engine in _ENGINES[1:]:
            candidate = rows[(engine, seed, 0)][split]
            if candidate["rankings"] != baseline["rankings"]:
                raise ValueError(f"{split} G0 rankings differ for seed {seed}")
            if candidate["scores"] != baseline["scores"]:
                raise ValueError(f"{split} G0 outcomes differ for seed {seed}")
        if set(baseline["scores"]) != set(tasks):
            raise ValueError("baseline exposure drift")


def _generation(
    rows: dict[tuple[str, int, int], dict[str, Any]],
    engine: str,
    generation: int,
    split: str,
    tasks: dict[str, Task],
) -> dict[str, float | int]:
    counts = [sum(rows[(engine, seed, generation)][split]["scores"].values()) for seed in _SEEDS]
    percentages = [count * 100 / len(tasks) for count in counts]
    return {
        "mean_passes": round(sum(counts) / len(counts), 9),
        "mean_success_pct": round(sum(percentages) / len(percentages), 9),
        "min_success_pct": round(min(percentages), 9),
        "max_success_pct": round(max(percentages), 9),
    }


def _comparison(
    rows: dict[tuple[str, int, int], dict[str, Any]],
    left: str,
    right: str,
    split: str,
    tasks: dict[str, Task],
) -> dict[str, Any]:
    family_values: dict[str, float] = {}
    for family in sorted({task.family_id for task in tasks.values()}):
        family_tasks = [task.id for task in tasks.values() if task.family_id == family]
        deltas = []
        for seed in _SEEDS:
            left_scores = rows[(left, seed, 5)][split]["scores"]
            right_scores = rows[(right, seed, 5)][split]["scores"]
            deltas.append(
                sum(left_scores[item] - right_scores[item] for item in family_tasks)
                / len(family_tasks)
            )
        family_values[family] = sum(deltas) / len(deltas)
    regressions = {
        engine: _protected_regressions(rows, engine, split, tasks) for engine in (left, right)
    }
    categories = {engine: _category_delta(rows, engine, split, tasks) for engine in (left, right)}
    return {
        "family_weighted_difference_pp": _bootstrap(family_values),
        "g5_protected_regressions_vs_g0": regressions,
        "g5_category_delta_pp_vs_g0": categories,
    }


def _protected_regressions(
    rows: dict[tuple[str, int, int], dict[str, Any]],
    engine: str,
    split: str,
    tasks: dict[str, Task],
) -> dict[str, float | int]:
    counts = []
    for seed in _SEEDS:
        baseline = rows[(engine, seed, 0)][split]["scores"]
        final = rows[(engine, seed, 5)][split]["scores"]
        counts.append(
            sum(
                task.critical and baseline[task.id] and not final[task.id]
                for task in tasks.values()
            )
        )
    return {"mean": round(sum(counts) / len(counts), 9), "min": min(counts), "max": max(counts)}


def _category_delta(
    rows: dict[tuple[str, int, int], dict[str, Any]],
    engine: str,
    split: str,
    tasks: dict[str, Task],
) -> dict[str, float]:
    groups: dict[str, list[str]] = defaultdict(list)
    for task in tasks.values():
        groups[task.category].append(task.id)
    result = {}
    for category, ids in sorted(groups.items()):
        values = []
        for seed in _SEEDS:
            baseline = rows[(engine, seed, 0)][split]["scores"]
            final = rows[(engine, seed, 5)][split]["scores"]
            values.append(sum(final[item] - baseline[item] for item in ids) / len(ids))
        result[category] = round(100 * sum(values) / len(values), 9)
    return result


def _bootstrap(values: dict[str, float]) -> dict[str, float]:
    points = list(values.values())
    rng = random.Random(_BOOTSTRAP_SEED)
    estimates = sorted(
        sum(points[rng.randrange(len(points))] for _ in points) / len(points)
        for _ in range(_SAMPLES)
    )
    return {
        "mean_pp": round(100 * sum(points) / len(points), 9),
        "ci95_lower_pp": round(100 * estimates[int(0.025 * _SAMPLES)], 9),
        "ci95_upper_pp": round(100 * estimates[int(0.975 * _SAMPLES)], 9),
        "families": len(points),
        "bootstrap_samples": _SAMPLES,
        "bootstrap_seed": _BOOTSTRAP_SEED,
    }


def _finite(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)
