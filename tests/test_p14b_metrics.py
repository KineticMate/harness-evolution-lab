from __future__ import annotations

from copy import deepcopy
from hashlib import sha256

import pytest

from hel.core.types import Task
from scripts.p14b_metrics import summarize


def _tasks(count: int, families: int, split: str) -> list[Task]:
    return [
        Task(
            id=f"{split}-{index}",
            family_id=f"{split}/family-{index % families}",
            category=f"cat-{index % 2}",
            split=split,
            dataset_version="test",
            query=f"q-{index}",
            relevant_groups=[[f"p-{index}"]],
            critical=index % 5 == 0,
        )
        for index in range(count)
    ]


def _result(tasks: list[Task], passed: set[str]) -> dict:
    rankings = {task.id: [f"p-{task.id}"] for task in tasks}
    return {
        "scores": {task.id: int(task.id in passed) for task in tasks},
        "rankings": rankings,
        "rankings_sha256": sha256(repr(rankings).encode()).hexdigest(),
        "calls": len(tasks),
        "cost_units": float(len(tasks)),
    }


def _rows(train: list[Task], fresh: list[Task]) -> list[dict]:
    baseline_train = {task.id for task in train[:30]}
    baseline_fresh = {task.id for task in fresh[:15]}
    rows = []
    for engine in ("hel", "gear", "random"):
        for seed in (11, 29, 47, 71, 97):
            for generation in range(6):
                plus = generation * ({"hel": 3, "gear": 2, "random": 1}[engine])
                train_ids = baseline_train | {task.id for task in train[30 : 30 + plus]}
                fresh_ids = baseline_fresh | {task.id for task in fresh[15 : 15 + plus]}
                rows.append(
                    {
                        "engine": engine,
                        "seed": seed,
                        "generation": generation,
                        "dev": _result(train, train_ids),
                        "fresh": _result(fresh, fresh_ids),
                    }
                )
    return rows


def test_summarize_allows_divergent_evolution_and_reports_generations():
    train, fresh = _tasks(117, 39, "dev"), _tasks(50, 25, "dev")
    result = summarize(_rows(train, fresh), train, fresh)
    assert result["per_generation"]["hel"]["5"]["dev"]["mean_passes"] == 45
    assert (
        result["g5_paired_differences"]["dev"]["hel_minus_gear"]["family_weighted_difference_pp"][
            "families"
        ]
        == 39
    )
    assert result["task_sets"]["fresh"] == {"tasks": 50, "families": 25}


def test_summarize_rejects_mismatched_baseline_rankings():
    train, fresh = _tasks(117, 39, "dev"), _tasks(50, 25, "dev")
    rows = _rows(train, fresh)
    index = next(
        index
        for index, row in enumerate(rows)
        if row["engine"] == "gear" and row["seed"] == 11 and row["generation"] == 0
    )
    bad = deepcopy(rows[index])
    bad["dev"]["rankings"][train[0].id] = ["different"]
    rows[index] = bad
    with pytest.raises(ValueError, match="G0 rankings differ"):
        summarize(rows, train, fresh)
