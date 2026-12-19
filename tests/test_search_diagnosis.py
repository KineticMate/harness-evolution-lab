from __future__ import annotations

import pytest

from hel.core.types import Task
from hel.evolution.search_diagnosis import (
    SearchObservation,
    aggregate_search_diagnoses,
    diagnose_search,
)


def task(task_id: str = "one", family_id: str = "family") -> Task:
    return Task(
        id=task_id,
        family_id=family_id,
        category="search",
        split="dev",
        dataset_version="unit",
        query="unit fixture",
        relevant_groups=[["a", "alternative-a"], ["b"]],
    )


def test_diagnoses_each_group_from_each_call_and_the_final_output() -> None:
    result = diagnose_search(task(), [["a", "x"], ["b", "y"]], ["a"])

    assert (result.missing_pool, result.lost_after_pool, result.covered) == (0, 1, 1)
    assert result.groups[0].call_coverage == (True, False)
    assert result.groups[0].first_missing_stage is None
    assert result.groups[1].call_coverage == (False, True)
    assert result.groups[1].first_missing_stage == "top"


def test_distinguishes_starvation_from_a_candidate_lost_in_ranking() -> None:
    result = diagnose_search(task(), [["a", "x"], ["y"]], ["x"])

    assert (result.missing_pool, result.lost_after_pool, result.covered) == (1, 1, 0)
    assert result.groups[0].first_missing_stage == "top"
    assert result.groups[1].first_missing_stage == "pool"


def test_aggregate_records_multiple_requests_in_one_family() -> None:
    observations = [
        SearchObservation(task("one"), [["x"]], ["x"]),
        SearchObservation(task("two"), [["a", "b"]], ["a"]),
        SearchObservation(task("three"), [["a", "b"]], ["a", "b"]),
    ]

    family = aggregate_search_diagnoses(observations)["family"]

    assert family.total_requests == 3
    assert family.failing_requests == 2
    assert family.candidate_starvation_support == 1
    assert family.ranking_support == 1
    assert family.no_issue_support == 1
    assert family.classification == "mixed"


@pytest.mark.parametrize(
    ("pools", "top"),
    [
        ([], []),
        ([["a", "a"]], []),
        ([["a"]], ["a", "a"]),
        ([["a"]], ["not-exposed"]),
        ([[""]], []),
    ],
)
def test_rejects_incomplete_or_invalid_exposure(pools: list[list[str]], top: list[str]) -> None:
    with pytest.raises(ValueError):
        diagnose_search(task(), pools, top)


def test_rejects_non_dev_and_duplicate_observations() -> None:
    non_dev = task().model_copy(update={"split": "selection"})
    with pytest.raises(ValueError, match="DEV"):
        diagnose_search(non_dev, [["a", "b"]], ["a"])

    observation = SearchObservation(task(), [["a", "b"]], ["a"])
    with pytest.raises(ValueError, match="duplicate"):
        aggregate_search_diagnoses([observation, observation])
