"""Trusted, bounded operators used by opt-in evolution recipes.

Operators only receive DEV evidence.  They cannot alter a candidate, evaluator,
gate, budget or release decision.  The current parent selector deliberately has
one safe choice: the incumbent selected by the previous full gate.  Adding a
selector that revisits an older parent requires a separate global-baseline gate.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Literal

from hel.core.harness import Harness
from hel.core.types import EvidencePack, Proposal
from hel.core.util import short_id

RankName = Literal["source", "predicted", "proposal-id"]
StopName = Literal["standard", "one-round"]
CriticName = Literal["none", "dev-playbook"]


@dataclass(frozen=True)
class OperatorPlan:
    """Versioned, declarative choices for trusted local operators."""

    parent: str = "incumbent-v1"
    rank: RankName = "source"
    stop: StopName = "standard"
    critic: CriticName = "none"
    critic_limit: int = 6

    def __post_init__(self) -> None:
        if not _OPERATOR_ID.fullmatch(self.parent):
            raise ValueError("Invalid parent selector identifier")
        if self.rank not in ("source", "predicted", "proposal-id"):
            raise ValueError("Unknown candidate rank operator")
        if self.stop not in ("standard", "one-round"):
            raise ValueError("Unknown stopping operator")
        if self.critic not in ("none", "dev-playbook") or not 1 <= self.critic_limit <= 12:
            raise ValueError("Invalid bounded critic configuration")

    def describe(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class ParentDecision:
    """A selector may retain the incumbent or abstain before a new round."""

    parent: Harness | None
    reason: str


ParentSelector = Callable[[Harness, tuple[Harness, ...]], ParentDecision]
_OPERATOR_ID = re.compile(r"[a-z][a-z0-9-]*-v[1-9][0-9]*")
_PARENT_SELECTORS: dict[str, ParentSelector] = {}


def register_parent_selector(identifier: str, selector: ParentSelector) -> None:
    """Register trusted Python code, never a name supplied by an experiment file."""

    if not _OPERATOR_ID.fullmatch(identifier):
        raise ValueError("Invalid parent selector identifier")
    if identifier in _PARENT_SELECTORS:
        raise ValueError(f"Parent selector already registered: {identifier}")
    _PARENT_SELECTORS[identifier] = selector


def _incumbent_selector(incumbent: Harness, _: tuple[Harness, ...]) -> ParentDecision:
    return ParentDecision(incumbent, "incumbent")


register_parent_selector("incumbent-v1", _incumbent_selector)


def select_parent(
    plan: OperatorPlan, incumbent: Harness, history: tuple[Harness, ...] = ()
) -> ParentDecision:
    """Resolve a trusted selector and reject any non-incumbent fallback.

    The current release gate compares candidates with their direct parent.  A
    selector may therefore only retain that parent or abstain.  A future global
    baseline gate can safely widen this contract.
    """

    try:
        decision = _PARENT_SELECTORS[plan.parent](incumbent, history)
    except KeyError as exc:
        raise ValueError(f"Unknown parent selector {plan.parent!r}") from exc
    if not isinstance(decision, ParentDecision) or not decision.reason:
        raise ValueError("Parent selector returned an invalid decision")
    if decision.parent is not None and decision.parent is not incumbent:
        raise ValueError("Parent selector cannot choose a non-incumbent harness")
    return decision


def rank_proposals(plan: OperatorPlan, proposals: list[Proposal]) -> list[Proposal]:
    """Stable ordering before materialisation.  Ties always use proposal ID."""

    if len({proposal.proposal_id for proposal in proposals}) != len(proposals):
        raise ValueError("Rank operator received duplicate proposal IDs")
    if plan.rank == "source":
        return proposals
    if plan.rank == "proposal-id":
        return sorted(proposals, key=lambda proposal: proposal.proposal_id)
    return sorted(
        proposals,
        key=lambda proposal: (-proposal.predicted_effect.expected_delta_pp, proposal.proposal_id),
    )


def stop_reason(plan: OperatorPlan, completed_rounds: int) -> str | None:
    """Return a recipe-local stop only after a fully completed round."""

    if plan.stop == "one-round" and completed_rounds >= 1:
        return "operator_one_round"
    return None


def review_dev_playbook(
    plan: OperatorPlan, evidence: EvidencePack, proposals: list[Proposal]
) -> dict[str, Any]:
    """Record bounded DEV-only coverage observations without rejecting proposals.

    This is intentionally a zero-call critic.  A future model critic must reserve
    through the normal spend ledger before it can be registered here.
    """

    if plan.critic == "none":
        return {"operator": "none", "model_calls": 0, "observations": []}
    targets = {cluster.category for cluster in evidence.clusters}
    observations: list[dict[str, object]] = []
    for proposal in proposals[: plan.critic_limit]:
        text = f"{proposal.mechanism} {proposal.hypothesis}".lower()
        covered = sorted(category for category in targets if category.lower() in text)
        observations.append(
            {
                "proposal_id": proposal.proposal_id,
                "covered_dev_categories": covered,
                "needs_human_review": not covered,
            }
        )
    return {
        "operator": "dev-playbook-v1",
        "model_calls": 0,
        "evidence_scope": "DEV only",
        "observation_limit": plan.critic_limit,
        "observations": observations,
        "audit_id": short_id("critic", *[proposal.proposal_id for proposal in proposals]),
    }
