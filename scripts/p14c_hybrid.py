"""HEL-guided successive halving for the P14.2c offline study.

The host owns all execution and score caching.  This controller only chooses
which public DEV cases to reveal next.  Every retained incumbent is verified
on the full DEV block before it can become a parent.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Mapping
from typing import Any, Protocol

from scripts.p14b_hel import _actions, _family_mean

_GENERATIONS = 5
_WIDTH = 3


class Lab(Protocol):
    """The small host-owned boundary used by the hybrid controller."""

    base: str
    families: Mapping[str, str]
    categories: Mapping[str, str]

    def scores(self, candidate_id: str, task_ids: list[str]) -> Mapping[str, int]: ...

    def create(self, generation: int, parent_id: str, candidate_id: str, action: str) -> str: ...

    def finish(self, generation: int, incumbent_id: str) -> None: ...


def _families_by_category(lab: Lab) -> dict[str, list[str]]:
    categories: dict[str, set[str]] = defaultdict(set)
    for task_id, family in lab.families.items():
        category = lab.categories.get(task_id)
        if not isinstance(category, str):
            raise ValueError("P14.2c needs a category for every task")
        categories[category].add(family)
    return {category: sorted(families) for category, families in sorted(categories.items())}


def _nested_families(
    by_category: Mapping[str, list[str]], rng: random.Random
) -> tuple[list[str], list[str]]:
    """Draw nested one- and two-third stratified prefixes from one shuffle."""
    small: list[str] = []
    medium: list[str] = []
    for category in sorted(by_category):
        families = list(by_category[category])
        rng.shuffle(families)
        small.extend(families[: max(1, math.ceil(len(families) / 3))])
        medium.extend(families[: max(1, math.ceil(2 * len(families) / 3))])
    return sorted(small), sorted(medium)


def _task_ids(lab: Lab, families: list[str]) -> list[str]:
    accepted = set(families)
    return sorted(task_id for task_id, family in lab.families.items() if family in accepted)


def _score(lab: Lab, candidate: str, ids: list[str]) -> dict[str, int]:
    values = dict(lab.scores(candidate, ids))
    if set(values) != set(ids) or any(
        type(value) is not int or value not in (0, 1) for value in values.values()
    ):
        raise ValueError("P14.2c scorer returned invalid binary outcomes")
    return values


def _partial_mean(values: Mapping[str, int], lab: Lab) -> float:
    families = {task: family for task, family in lab.families.items() if task in values}
    return _family_mean(values, families)


def _best(candidates: list[str], values: Mapping[str, Mapping[str, int]], lab: Lab) -> list[str]:
    """Sort by observed family mean with candidate ID as the fixed tie break."""
    return sorted(
        candidates, key=lambda candidate: (-_partial_mean(values[candidate], lab), candidate)
    )


def run(seed: int, lab: Lab) -> dict[str, Any]:
    """Run five HEL-proposed generations with 3 -> 2 -> 1 halving.

    Each generation evaluates three candidates on roughly one third of the
    families, promotes two to roughly two thirds, then fully verifies one.
    The full candidate replaces its incumbent only on a strict full-block
    family-success improvement.
    """
    if type(seed) is not int:
        raise TypeError("P14.2c seed must be an integer")
    if not lab.base or not lab.families:
        raise ValueError("P14.2c needs a nonempty baseline and task mapping")
    if set(lab.families) != set(lab.categories):
        raise ValueError("P14.2c task categories do not match task IDs")

    all_ids = sorted(lab.families)
    incumbent = lab.base
    incumbent_values = _score(lab, incumbent, all_ids)
    incumbent_mean = _family_mean(incumbent_values, lab.families)
    action_rng = random.Random(seed)
    strata = _families_by_category(lab)
    generations: list[dict[str, Any]] = []

    for generation in range(1, _GENERATIONS + 1):
        choices = _actions("hel", generation, incumbent, lab, action_rng)
        sampling_rng = random.Random(f"{seed}:hybrid:{generation}")
        small_families, medium_families = _nested_families(strata, sampling_rng)
        small_ids = _task_ids(lab, small_families)
        medium_ids = _task_ids(lab, medium_families)

        records: dict[str, dict[str, Any]] = {}
        observed: dict[str, dict[str, int]] = {}
        for action in choices["actions"]:
            candidate = f"hybrid-g{generation}-{action}"
            records[candidate] = {
                "id": candidate,
                "action": action,
                "harness_sha": lab.create(generation, incumbent, candidate, action),
                "stages": [],
            }
            observed[candidate] = _score(lab, candidate, small_ids)
            records[candidate]["stages"].append(
                {
                    "stage": "one_third",
                    "tasks": len(small_ids),
                    "families": len(small_families),
                    "family_success": _partial_mean(observed[candidate], lab),
                }
            )

        promoted_two = _best(list(records), observed, lab)[:2]
        for candidate in promoted_two:
            observed[candidate].update(_score(lab, candidate, medium_ids))
            records[candidate]["stages"].append(
                {
                    "stage": "two_thirds",
                    "tasks": len(medium_ids),
                    "families": len(medium_families),
                    "family_success": _partial_mean(observed[candidate], lab),
                }
            )

        promoted_one = _best(promoted_two, observed, lab)[0]
        observed[promoted_one] = _score(lab, promoted_one, all_ids)
        final_mean = _family_mean(observed[promoted_one], lab.families)
        records[promoted_one]["stages"].append(
            {
                "stage": "full",
                "tasks": len(all_ids),
                "families": len(set(lab.families.values())),
                "family_success": final_mean,
            }
        )
        winner = promoted_one if final_mean > incumbent_mean else incumbent
        retained = winner == incumbent
        if not retained:
            incumbent, incumbent_values, incumbent_mean = winner, observed[winner], final_mean
        lab.finish(generation, incumbent)
        generations.append(
            {
                "generation": generation,
                "parent": generations[-1]["winner"] if generations else lab.base,
                "actions": choices["actions"],
                "native_priorities": choices["native"],
                "unmatched_native": choices["unmatched_native"],
                "candidates": list(records.values()),
                "promoted_two": promoted_two,
                "promoted_one": promoted_one,
                "winner": incumbent,
                "winner_family_success": incumbent_mean,
                "retained_parent": retained,
            }
        )

    return {
        "engine": "hybrid",
        "seed": seed,
        "generations": generations,
        "finalist": incumbent,
        "final_family_success": incumbent_mean,
        "full_evaluations": 1 + _GENERATIONS,
    }
