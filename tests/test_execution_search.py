from __future__ import annotations

from collections.abc import Callable

import yaml

from hel.adapters.search.policies import RETRIEVAL
from hel.core.harness import Harness
from hel.core.types import Task
from hel.evolution.execution_search import (
    Diagnosis,
    Probe,
    compare,
    diagnosis,
    execution_edits,
    shortlist,
)
from hel.evolution.search_diagnosis import SearchObservation


def _task(task_id: str, family_id: str, relevant: str = "wanted") -> Task:
    return Task(
        id=task_id,
        family_id=family_id,
        category="search",
        split="dev",
        dataset_version="unit",
        query="unit fixture",
        relevant_groups=[[relevant]],
    )


def _observation(task: Task, pools: list[list[str]], top: list[str]) -> SearchObservation:
    return SearchObservation(task=task, pools=pools, top=top)


def _with_execution(variant: Callable[[dict[str, str]], Harness]) -> Harness:
    return variant(
        {
            RETRIEVAL: (
                "k1: 1.2\nb: 0.75\nfield_weights:\n"
                "  title: 2.0\n  category: 1.0\n  description: 0.5\n  attributes: 1.0\n"
                "candidate_pool: 20\ntop_k: 5\nexecution:\n"
                "  split: clauses\n  calls: 2\n  merge: score\n"
            )
        }
    )


def test_support_gate_requires_missing_candidates_in_two_families(harness: Harness) -> None:
    one_family = diagnosis([_observation(_task("one", "f1"), [["other"]], ["other"])])
    two_families = diagnosis(
        [
            _observation(_task("one", "f1"), [["other"]], ["other"]),
            _observation(_task("two", "f2"), [["other"]], ["other"]),
        ]
    )

    assert execution_edits(harness, one_family) == {}
    assert execution_edits(harness, two_families)


def test_shortlist_follows_changed_observed_outcomes_not_plan_name() -> None:
    task = _task("one", "family")
    before = [_observation(task, [["wanted", "other"]], ["other"])]
    better = [_observation(task, [["wanted", "other"]], ["wanted"])]
    unchanged = [_observation(task, [["wanted", "other"]], ["other"])]

    assert shortlist(
        {"split": compare(before, better), "single-lookup": compare(before, unchanged)},
        seed=7,
        width=1,
    ) == ["split"]
    assert shortlist(
        {"split": compare(before, unchanged), "single-lookup": compare(before, better)},
        seed=7,
        width=1,
    ) == ["single-lookup"]


def test_guarded_no_regression_beats_a_candidate_with_a_guard_loss() -> None:
    task = _task("one", "family")
    before = [_observation(task, [["wanted", "other"]], ["wanted"])]
    safe = compare(before, before)
    regressed = compare(before, [_observation(task, [["wanted", "other"]], ["other"])])

    assert regressed.guard_losses == 1
    assert shortlist({"safe": safe, "regressed": regressed}, seed=3, width=1) == ["safe"]


def test_shortlist_keeps_a_distinct_tie_before_an_equivalent_outcome() -> None:
    tied = Probe(1, 0, 0, 1, 1, 2, "same")
    diverse = Probe(1, 0, 0, 1, 1, 2, "different")

    result = shortlist({"first": tied, "second": tied, "diverse": diverse}, seed=11, width=2)

    assert "diverse" in result
    assert len(result) == 2


def test_execution_mutations_are_one_neighbor_apart_and_keep_rollback(
    variant: Callable[[dict[str, str]], Harness],
) -> None:
    parent = _with_execution(variant)
    choices = execution_edits(parent, Diagnosis(0, 0, 0, 0, 2))

    assert "single-lookup" in choices
    original = parent.yaml(RETRIEVAL)["execution"]
    assert isinstance(original, dict)
    for name, proposal in choices.items():
        changed = yaml.safe_load(proposal.edits[RETRIEVAL]).get("execution")
        if name == "single-lookup":
            assert changed is None
        else:
            assert isinstance(changed, dict)
            assert sum(changed[key] != original[key] for key in original) == 1
