from __future__ import annotations

from hashlib import sha256

import pytest

from hel.core.types import Task
from hel.evolution.execution_search import Probe
from hel.evolution.probe_budget import pilot, stop_reason, survivors


def _task(task_id: str, family_id: str, category: str = "list", split: str = "dev") -> Task:
    return Task(
        id=task_id,
        family_id=family_id,
        category=category,
        split=split,
        dataset_version="unit",
        query=task_id,
        relevant_groups=[["wanted"]],
    )


def _paired(family_id: str) -> list[Task]:
    return [
        _task(f"list-{family_id}", family_id),
        _task(f"single-{family_id}", family_id, "single"),
    ]


def test_pilot_selects_six_complete_families_by_family_hash() -> None:
    tasks = [task for family in reversed(range(8)) for task in _paired(f"family-{family}")]

    chosen = pilot(tasks)

    expected = sorted(
        {task.family_id for task in tasks}, key=lambda value: sha256(value.encode()).digest()
    )[:6]
    assert {task.family_id for task in chosen} == set(expected)
    assert len(chosen) == 12
    for family_id in expected:
        assert {task.category for task in chosen if task.family_id == family_id} == {
            "list",
            "single",
        }


@pytest.mark.parametrize(
    "tasks, match",
    [
        ([_task("other", "family", split="selection")], "DEV"),
        ([_task("list", "family")], "list and single"),
        ([_task("same", "one"), _task("same", "two", "single")], "distinct"),
    ],
)
def test_pilot_rejects_bad_dev(tasks: list[Task], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        pilot(tasks, size=1)


def test_survivors_keeps_distinct_paired_outcomes_before_duplicates() -> None:
    duplicate = Probe(1, 0, 0, 1, 1, 1, "same")
    diverse = Probe(1, 0, 0, 1, 1, 1, "different")

    selected = survivors(
        {"named-first": duplicate, "named-second": duplicate, "other": diverse}, 7, 2
    )

    assert "other" in selected
    assert len(selected) == 2


def test_stop_reason_requires_a_full_window_without_positive_dev_gain() -> None:
    assert stop_reason([0]) is None
    assert stop_reason([0, -1]) == "no_dev_improvement"
    assert stop_reason([-1, 2, 0]) is None
    with pytest.raises(ValueError, match="patience"):
        stop_reason([], patience=0)
