"""Trusted, bounded operators used by opt-in evolution recipes.

Operators only receive DEV evidence.  They cannot alter a candidate, evaluator,
gate, budget or release decision.  The current parent selector deliberately has
one safe choice: the incumbent selected by the previous full gate.  Adding a
selector that revisits an older parent requires a separate global-baseline gate.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from hel.control.policy import SelectionGate
from hel.core.harness import Harness
from hel.core.types import (
    CandidateVerdict,
    EvidencePack,
    PairedReport,
    Proposal,
    ScoredRun,
    SelectionDecision,
)
from hel.core.util import short_id
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evolution.selection import decide, paired_decision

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


@dataclass(frozen=True)
class ArchiveEntry:
    """One DEV-scored harness retained in a bounded multi-parent archive."""

    harness: Harness
    parent_sha: str | None = None
    dev_score: float = 0.0
    children_tried: int = 0
    stalled_rounds: int = 0
    best_child_delta_pp: float = 0.0
    round_added: int = 0

    def priority(self) -> float:
        """Deterministic DGM/HGM branch priority combining DEV score, potential and stalls."""
        potential_bonus = 0.005 * max(0.0, self.best_child_delta_pp)
        exploration_bonus = 0.05 / (1 + self.children_tried)
        stall_penalty = 0.15 * self.stalled_rounds
        return round(self.dev_score + potential_bonus + exploration_bonus - stall_penalty, 6)

    def describe(self) -> dict[str, object]:
        return {
            "harness_sha": self.harness.sha,
            "parent_sha": self.parent_sha,
            "dev_score": self.dev_score,
            "children_tried": self.children_tried,
            "stalled_rounds": self.stalled_rounds,
            "best_child_delta_pp": self.best_child_delta_pp,
            "round_added": self.round_added,
            "priority": self.priority(),
        }


@dataclass(frozen=True)
class ArchiveParentDecision:
    """Parent chosen by a bounded archive together with the required global baseline."""

    parent: Harness
    global_incumbent: Harness
    reason: str
    requires_global_baseline_gate: bool


class ParentArchive:
    """Bounded ``top-k`` parent archive for opt-in multi-parent exploration.

    The global incumbent is never evicted. Any branch starting from a non-incumbent
    archived parent must be judged against ``global_incumbent`` on SELECTION via
    :func:`evaluate_against_global_incumbent`.
    """

    def __init__(self, max_size: int = 3) -> None:
        if not 1 <= max_size <= 8:
            raise ValueError("ParentArchive max_size must be between 1 and 8")
        self.max_size = max_size
        self._entries: dict[str, ArchiveEntry] = {}

    @property
    def entries(self) -> tuple[ArchiveEntry, ...]:
        return tuple(
            sorted(
                self._entries.values(),
                key=lambda item: (-item.priority(), item.children_tried, item.harness.sha),
            )
        )

    def __len__(self) -> int:
        return len(self._entries)

    def record(
        self,
        harness: Harness,
        *,
        dev_score: float,
        parent_sha: str | None = None,
        round_added: int = 0,
        global_incumbent_sha: str | None = None,
    ) -> ArchiveEntry:
        existing = self._entries.get(harness.sha)
        if existing is not None:
            updated = replace(
                existing,
                dev_score=max(existing.dev_score, dev_score),
                parent_sha=existing.parent_sha or parent_sha,
            )
            self._entries[harness.sha] = updated
            return updated

        entry = ArchiveEntry(
            harness=harness,
            parent_sha=parent_sha,
            dev_score=dev_score,
            round_added=round_added,
        )
        self._entries[harness.sha] = entry

        while len(self._entries) > self.max_size:
            protected = {harness.sha}
            if global_incumbent_sha is not None:
                protected.add(global_incumbent_sha)
            evictable = [e for sha, e in self._entries.items() if sha not in protected]
            if not evictable:
                break
            worst = min(
                evictable,
                key=lambda item: (item.priority(), -item.children_tried, item.harness.sha),
            )
            del self._entries[worst.harness.sha]
        return entry

    def record_branch_outcome(
        self, parent_sha: str, *, promoted: bool, best_child_delta_pp: float = 0.0
    ) -> None:
        entry = self._entries.get(parent_sha)
        if entry is None:
            return
        self._entries[parent_sha] = replace(
            entry,
            children_tried=entry.children_tried + 1,
            stalled_rounds=0 if promoted else entry.stalled_rounds + 1,
            best_child_delta_pp=max(entry.best_child_delta_pp, best_child_delta_pp),
        )

    def lineage_for(self, harness_sha: str) -> tuple[str, ...]:
        """Return cycle-safe ``(harness_sha, parent_sha, ...)`` for lineage memory."""
        chain: list[str] = []
        seen: set[str] = set()
        cursor: str | None = harness_sha
        while cursor is not None and cursor not in seen:
            seen.add(cursor)
            chain.append(cursor)
            entry = self._entries.get(cursor)
            cursor = entry.parent_sha if entry is not None else None
        return tuple(chain)

    def select_next_parent(
        self, global_incumbent: Harness, *, allow_revisit: bool = True
    ) -> ArchiveParentDecision:
        if global_incumbent.sha not in self._entries:
            self.record(
                global_incumbent,
                dev_score=0.0,
                global_incumbent_sha=global_incumbent.sha,
            )
        if not allow_revisit or len(self._entries) <= 1:
            return ArchiveParentDecision(
                parent=global_incumbent,
                global_incumbent=global_incumbent,
                reason="incumbent",
                requires_global_baseline_gate=False,
            )
        chosen = self.entries[0]
        is_revisit = chosen.harness.sha != global_incumbent.sha
        reason = (
            f"archive_revisit(priority={chosen.priority():.3f}, "
            f"children_tried={chosen.children_tried})"
            if is_revisit
            else "archive_incumbent"
        )
        return ArchiveParentDecision(
            parent=chosen.harness,
            global_incumbent=global_incumbent,
            reason=reason,
            requires_global_baseline_gate=is_revisit,
        )

    def describe(self) -> list[dict[str, object]]:
        return [entry.describe() for entry in self.entries]


@dataclass(frozen=True)
class GlobalBaselineVerdict:
    """SELECTION verdict evaluated strictly against the global incumbent."""

    source_parent_sha: str
    global_incumbent_sha: str
    candidate_sha: str
    report: PairedReport
    status: str
    reasons: list[str]
    decision: SelectionDecision


def evaluate_against_global_incumbent(
    round_id: str,
    proposal_id: str,
    *,
    source_parent_sha: str,
    global_incumbent_sha: str,
    candidate_sha: str,
    global_incumbent_runs: list[ScoredRun],
    candidate_runs: list[ScoredRun],
    dataset: Dataset,
    gate: SelectionGate,
    changed_lines: int = 1,
) -> GlobalBaselineVerdict:
    """Compare a candidate against the global incumbent, never only a weaker parent."""
    report = build_report(global_incumbent_runs, candidate_runs, dataset)
    status, reasons = paired_decision(report, gate)
    eligible = status == "ELIGIBLE_FOR_RELEASE_CHECK"
    verdict = CandidateVerdict(
        proposal_id=proposal_id,
        candidate_sha=candidate_sha,
        stage="eligible" if eligible else "selection",
        eligible=eligible,
        selection_delta_pp=report.delta_pp,
        cost_multiplier=report.cost_multiplier,
        reasons=reasons,
    )
    decision = decide(
        round_id,
        global_incumbent_sha,
        [verdict],
        {proposal_id: changed_lines},
        gate=gate,
        reports={proposal_id: report},
    )
    return GlobalBaselineVerdict(
        source_parent_sha=source_parent_sha,
        global_incumbent_sha=global_incumbent_sha,
        candidate_sha=candidate_sha,
        report=report,
        status=status,
        reasons=reasons,
        decision=decision,
    )
