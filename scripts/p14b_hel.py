"""Independent HEL and random-search controllers for the P14.2b offline lab.

This module contains control flow only.  The caller owns candidate creation,
task execution and scoring through ``lab``.  Keeping those operations outside
the controllers makes it possible to give HEL, GEAR and the random control the
same evaluated candidate budget.
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any, Literal, Protocol, cast

from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.core.harness import Harness
from hel.core.types import EvidencePack, Proposal
from hel.evolution.operators import OperatorPlan, rank_proposals, select_parent
from hel.evolution.proposer import ProposerContext

Strategy = Literal["hel", "random"]
_GENERATIONS = 5
_CANDIDATES = 3


class Lab(Protocol):
    """Host-owned data and execution boundary for one P14.2b arm."""

    families: Mapping[str, str]
    base: str

    def options(self, parent_id: str) -> Mapping[str, Proposal]: ...

    def harness(self, parent_id: str) -> Harness: ...

    def evidence(self, parent_id: str) -> EvidencePack: ...

    def create(self, generation: int, parent_id: str, candidate_id: str, action: str) -> str: ...

    def scores(self, candidate_id: str, task_ids: list[str]) -> Mapping[str, int]: ...

    def finish(self, generation: int, incumbent_id: str) -> None: ...


def _family_mean(scores: Mapping[str, int], families: Mapping[str, str]) -> float:
    """Return the unweighted mean of task-family success means."""
    if set(scores) != set(families):
        raise ValueError("P14.2b scores must cover every task exactly once")
    grouped: dict[str, list[int]] = {}
    for task_id, family in families.items():
        value = scores[task_id]
        if type(value) is not int or value not in (0, 1):
            raise ValueError("P14.2b scores must be binary integers")
        grouped.setdefault(family, []).append(value)
    if not grouped:
        raise ValueError("P14.2b needs at least one family")
    return round(sum(sum(values) / len(values) for values in grouped.values()) / len(grouped), 12)


def _match_native(
    native: list[Proposal], options: Mapping[str, Proposal]
) -> tuple[list[str], list[str]]:
    """Map native HEL proposals to the common legal-action catalogue."""
    chosen: list[str] = []
    unknown: list[str] = []
    for proposal in native:
        matches = [
            action
            for action, option in options.items()
            if action == proposal.mechanism or option.edits == proposal.edits
        ]
        if not matches:
            unknown.append(proposal.mechanism)
            continue
        action = sorted(matches)[0]
        if action not in chosen:
            chosen.append(action)
    return chosen, unknown


def _actions(
    strategy: Strategy, generation: int, parent_id: str, lab: Lab, rng: random.Random
) -> dict[str, Any]:
    options = dict(lab.options(parent_id))
    if len(options) < _CANDIDATES:
        raise ValueError("P14.2b requires at least three legal actions per generation")
    if strategy == "random":
        actions = rng.sample(sorted(options), _CANDIDATES)
        return {"actions": actions, "options": options, "native": [], "unmatched_native": []}

    parent = select_parent(OperatorPlan(), lab.harness(parent_id)).parent
    if parent is None:
        raise ValueError("HEL parent selector abstained")
    context = ProposerContext(
        lab.evidence(parent_id), parent.manifest, parent.sha, dict(parent.files)
    )
    native = rank_proposals(
        OperatorPlan(rank="predicted"), HeuristicSearchProposer().propose(context, len(options))
    )
    prioritized, unmatched = _match_native(native, options)
    actions = prioritized[:_CANDIDATES]
    exploration = [action for action in sorted(options) if action not in actions]
    needed = _CANDIDATES - len(actions)
    if needed:
        actions.extend(rng.sample(exploration, needed))
    if len(actions) != _CANDIDATES:
        raise ValueError("HEL could not select three distinct legal actions")
    return {
        "actions": actions,
        "options": options,
        "native": [proposal.mechanism for proposal in native],
        "unmatched_native": unmatched,
    }


def run(strategy: str, seed: int, lab: Lab) -> dict[str, Any]:
    """Run five generations with three fresh full-block candidates each.

    A tied generation retains the incumbent.  The random arm samples solely
    from legal action names and never reads evidence or previous scores when it
    chooses actions.
    """
    if strategy not in ("hel", "random"):
        raise ValueError("P14.2b strategy must be 'hel' or 'random'")
    checked_strategy = cast(Strategy, strategy)
    if type(seed) is not int:
        raise TypeError("P14.2b seed must be an integer")
    if not isinstance(lab.base, str) or not lab.base:
        raise ValueError("P14.2b lab needs a base candidate ID")
    task_ids = sorted(lab.families)
    if not task_ids or len(set(lab.families.values())) < 1:
        raise ValueError("P14.2b lab needs task-family mappings")

    current = lab.base
    incumbent_scores = dict(lab.scores(current, task_ids))
    incumbent_mean = _family_mean(incumbent_scores, lab.families)
    rng = random.Random(seed)
    generations: list[dict[str, Any]] = []
    for generation in range(1, _GENERATIONS + 1):
        choices = _actions(checked_strategy, generation, current, lab, rng)
        candidates: list[dict[str, Any]] = []
        winner_id = current
        winner_mean = incumbent_mean
        for action in choices["actions"]:
            candidate_id = f"{strategy}-g{generation}-{action}"
            harness_sha = lab.create(generation, current, candidate_id, action)
            values = dict(lab.scores(candidate_id, task_ids))
            mean = _family_mean(values, lab.families)
            candidates.append(
                {
                    "id": candidate_id,
                    "action": action,
                    "harness_sha": harness_sha,
                    "family_success": mean,
                    "task_successes": sum(values.values()),
                }
            )
            if mean > winner_mean:
                winner_id, winner_mean = candidate_id, mean
        retained = winner_id == current
        current, incumbent_mean = winner_id, winner_mean
        lab.finish(generation, current)
        generations.append(
            {
                "generation": generation,
                "parent": generations[-1]["winner"] if generations else lab.base,
                "actions": choices["actions"],
                "native_priorities": choices["native"],
                "unmatched_native": choices["unmatched_native"],
                "candidates": candidates,
                "winner": current,
                "winner_family_success": incumbent_mean,
                "retained_parent": retained,
            }
        )
    return {
        "engine": strategy,
        "seed": seed,
        "generations": generations,
        "finalist": current,
        "final_family_success": incumbent_mean,
        "evaluations": 1 + _GENERATIONS * _CANDIDATES,
    }
