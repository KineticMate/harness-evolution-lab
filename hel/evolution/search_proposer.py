"""Rank a finite product-search action menu from DEV-only failure evidence.

The proposer does not construct an edit, run an agent, or inspect a dataset.  A
host supplies an already schema-checked menu of declarative ``Proposal`` values.
That boundary lets an experiment share exactly the same legal mutations across
controllers while still giving the HEL controller a reproducible diagnosis rule.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from hel.core.types import FailureCluster, Proposal
from hel.evolution.proposer import ProposerContext


@dataclass(frozen=True)
class RankedAction:
    """One legal action and the DEV evidence that placed it in the menu."""

    action: str
    proposal: Proposal
    score: float
    categories: tuple[str, ...]


# These are mechanism families, not a sequence of known good edits.  The action
# catalogue remains the authority for what is actually legal on this parent.
_CATEGORY_WEIGHTS: dict[str, dict[str, float]] = {
    "constraint_lost": {"constraint-filter": 1.0},
    "vocabulary_gap": {
        "mined-expansions": 1.0,
        "fallback-expand": 0.3,
        "expansion-weight-0.8": 0.2,
        "expansion-weight-1.0": 0.2,
    },
    "no_results": {
        "fallback-expand": 0.8,
        "mined-expansions": 0.7,
        "expansion-weight-0.8": 0.3,
        "expansion-weight-1.0": 0.3,
    },
    "retrieval_miss": {
        "mined-expansions": 0.7,
        "fallback-expand": 0.5,
        "description-weight": 0.3,
        "weight-title-1": 0.2,
        "weight-title-3": 0.2,
        "weight-attributes-0.5": 0.2,
        "weight-attributes-2": 0.2,
        "weight-category-0.5": 0.2,
        "weight-category-2": 0.2,
    },
    "category_collapse": {
        "intent-ranking": 0.8,
        "generic-cue-routing": 0.7,
        "broad-default-routing": 0.6,
        "diversify-precise-1": 0.5,
        "diversify-precise-2": 0.5,
        "diversify-precise-3": 0.5,
    },
    "ranking_miss": {
        "intent-ranking": 0.8,
        "description-weight": 0.7,
        "weight-title-1": 0.4,
        "weight-title-3": 0.4,
        "weight-description-0": 0.4,
        "weight-description-2": 0.4,
        "weight-attributes-0.5": 0.3,
        "weight-attributes-2": 0.3,
        "weight-category-0.5": 0.3,
        "weight-category-2": 0.3,
        "bm25-k1-0.5": 0.2,
        "bm25-k1-2": 0.2,
        "bm25-b-0.25": 0.2,
        "bm25-b-1": 0.2,
    },
}

_SEVERITY = {"low": 0.5, "medium": 1.0, "high": 1.5, "critical": 2.0}


def _history_multiplier(context: ProposerContext, action: str) -> float:
    """Lower priority for a repeatedly ineffective DEV mechanism.

    This only uses completed DEV attempts supplied by the host.  A prior good
    result receives no bonus because its policy may already be part of the
    current parent.  A prior regression removes the action from this short
    horizon, allowing the caller to retain it only as explicit exploration.
    """

    attempts = [item for item in context.history if item.mechanism == action]
    if not attempts:
        return 1.0
    if any(item.dev_violations for item in attempts):
        return 0.0
    observed = [item.dev_objective_gain for item in attempts if item.dev_objective_gain is not None]
    if observed and max(observed) <= 0:
        return 0.25
    return 0.6


def _action_categories(action: str, clusters: Sequence[FailureCluster]) -> tuple[str, ...]:
    return tuple(
        cluster.category
        for cluster in clusters
        if _CATEGORY_WEIGHTS.get(cluster.category, {}).get(action, 0.0) > 0
    )


def rank_product_search_actions(
    context: ProposerContext, options: Mapping[str, Proposal]
) -> list[RankedAction]:
    """Return every supplied legal action ranked by current DEV evidence.

    Equal evidence stays tied in ``score``.  The caller owns any seeded choice
    among ties, avoiding a proposal identifier as an implicit quality signal.
    """

    clusters = tuple(context.evidence.clusters)
    ranked: list[RankedAction] = []
    for action, proposal in options.items():
        score = 0.0
        for cluster in clusters:
            relevance = _CATEGORY_WEIGHTS.get(cluster.category, {}).get(action, 0.0)
            score += relevance * cluster.count * _SEVERITY[cluster.severity]
        score *= _history_multiplier(context, action)
        ranked.append(
            RankedAction(
                action=action,
                proposal=proposal,
                score=round(score, 8),
                categories=_action_categories(action, clusters),
            )
        )
    return sorted(ranked, key=lambda item: -item.score)


class EvidenceRankedSearchProposer:
    """A standard proposer facade for a host-provided finite action catalogue.

    ``options`` is injected at construction because the public ``Proposer``
    contract intentionally has no dataset or filesystem access.  Without an
    injected menu, this class ranks the native product-search proposals that
    can be created from the current mutable files.  It remains a usable CLI
    proposer while the comparison host can supply the wider common menu.
    """

    name = "evidence-ranked-search-v1"
    learns_from_history = True

    def __init__(self, options: Mapping[str, Proposal] | None = None):
        self._options = dict(options) if options is not None else None

    def _dynamic_options(self, context: ProposerContext) -> dict[str, Proposal]:
        # Local import avoids making this generic evolution module own the
        # search adapter or creating a module import cycle at package startup.
        from hel.adapters.search.proposer import HeuristicSearchProposer

        proposals = HeuristicSearchProposer().propose(context, 64)
        return {proposal.mechanism: proposal for proposal in proposals}

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        if count < 1:
            raise ValueError("proposal count must be positive")
        options = self._options if self._options is not None else self._dynamic_options(context)
        ranked = rank_product_search_actions(context, options)
        return [item.proposal for item in ranked[:count]]
