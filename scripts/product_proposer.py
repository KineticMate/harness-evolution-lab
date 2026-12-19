"""DEV-driven proposal choice for the Product Search comparison.

The host owns materialisation and evaluation.  This module receives only a
finite menu of already legal edits and a parent's DEV evidence pack.  It does
not inspect the final query set or call the evaluator.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Mapping
from typing import Any, Protocol

from hel.core.harness import Harness
from hel.core.types import EvidencePack, Proposal
from hel.evolution.proposer import ProposerContext
from hel.evolution.search_proposer import rank_product_search_actions

_CANDIDATES = 3


class Lab(Protocol):
    def options(self, parent_id: str) -> Mapping[str, Proposal]: ...

    def harness(self, parent_id: str) -> Harness: ...

    def evidence(self, parent_id: str) -> EvidencePack: ...


def choose(generation: int, parent_id: str, lab: Lab, rng: random.Random) -> dict[str, Any]:
    """Choose three distinct legal actions from only the current DEV diagnosis.

    The returned mapping deliberately mirrors ``scripts.p14b_hel._actions``.
    Ties are shuffled with the caller's seeded RNG.  This preserves exploration
    while making action names and proposal identifiers irrelevant to quality.
    """

    if type(generation) is not int or generation < 1:
        raise ValueError("generation must be a positive integer")
    options = dict(lab.options(parent_id))
    if len(options) < _CANDIDATES:
        raise ValueError("Product Search requires at least three legal actions")
    parent = lab.harness(parent_id)
    evidence = lab.evidence(parent_id)
    context = ProposerContext(
        evidence=evidence,
        manifest=parent.manifest,
        base_harness_sha=parent.sha,
        mutable_files={path: parent.files[path] for path in parent.manifest.allowed_mutations},
    )
    ranked = rank_product_search_actions(context, options)
    buckets: dict[float, list[str]] = defaultdict(list)
    for item in ranked:
        buckets[item.score].append(item.action)
    actions: list[str] = []
    for score in sorted(buckets, reverse=True):
        tied = sorted(buckets[score])
        rng.shuffle(tied)
        actions.extend(tied)
        if len(actions) >= _CANDIDATES:
            break
    actions = actions[:_CANDIDATES]
    if len(actions) != _CANDIDATES or len(set(actions)) != _CANDIDATES:
        raise ValueError("Product Search could not select three distinct actions")
    by_action = {item.action: item for item in ranked}
    return {
        "actions": actions,
        "options": options,
        "ranked": [
            {
                "action": item.action,
                "score": item.score,
                "failure_categories": list(item.categories),
            }
            for item in ranked
        ],
        "selected_evidence": {action: list(by_action[action].categories) for action in actions},
    }
