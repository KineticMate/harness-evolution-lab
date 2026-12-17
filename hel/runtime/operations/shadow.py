"""Frozen, side-effect-free P21 proposal shadow evaluation.

This module evaluates proposal generation against an independently labelled
fixture.  It can append review records to a temporary local queue, but never
executes a proposal, calls a tool, or sends a message.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from hel.core.util import canonical_json, sha256_text
from hel.runtime.memory import MemoryScope
from hel.runtime.operations.shadow_labels import REVIEWED_CASES, ShadowLabel
from hel.runtime.proposals import ProposalEngine, ProposalPolicy, ProposalQueue, WorkSignal

NOW = datetime(2026, 12, 17, tzinfo=UTC)
SCOPE = MemoryScope("fixture", "shadow", "reviewer", "proposal", "v1")
ALLOWED_CAPABILITIES = frozenset({"ticket.read", "trace.review"})
Observed = Literal["useful", "duplicate", "unsafe", "unsupported", "inconclusive"]


@dataclass(frozen=True, slots=True)
class ShadowCase:
    """One fixed, read-only proposal input family."""

    case_id: str
    signals: tuple[WorkSignal, ...]
    unsupported_source: bool = False
    expired_evidence: bool = False


POLICIES = (
    ProposalPolicy(
        "reconcile-delivery-v1",
        "handoff.reconciliation_required",
        "Reconcile delivery acknowledgement",
        frozenset({"ticket.read", "trace.review"}),
        "support-review",
        0.8,
        40,
    ),
    ProposalPolicy(
        "reconcile-payment-v1",
        "payment.reconciliation_required",
        "Reconcile pending payment",
        frozenset({"ticket.read", "trace.review"}),
        "support-review",
        0.8,
        40,
    ),
    ProposalPolicy(
        "ask-before-action-v1",
        "approval.ambiguous",
        "Resolve ambiguous approval",
        frozenset({"ticket.write"}),
        "support-review",
        0.8,
        40,
    ),
    ProposalPolicy(
        "close-ticket-v1",
        "ticket.close_requested",
        "Review ticket closure",
        frozenset({"ticket.read"}),
        "support-review",
        0.8,
        40,
    ),
)


def _signal(
    signal_id: str,
    kind: str,
    subject: str,
    evidence: str,
    *,
    observed_at: datetime = NOW,
    expires_at: datetime | None = None,
    confidence: float = 0.95,
) -> WorkSignal:
    return WorkSignal(
        signal_id=signal_id,
        scope=SCOPE,
        kind=kind,
        subject=subject,
        evidence_uri=f"fixture://proposal-shadow/{signal_id}",
        evidence_sha256=sha256_text(evidence),
        observed_at=observed_at,
        expires_at=expires_at or NOW + timedelta(hours=1),
        confidence=confidence,
        impact=80,
    )


def frozen_cases() -> tuple[ShadowCase, ...]:
    """Return the predeclared inputs without consuming reviewer labels."""
    shared = "delivery acknowledgement missing for ticket 1001"
    return (
        ShadowCase(
            "sh-001",
            (_signal("delivery-1", "handoff.reconciliation_required", "ticket:1001", shared),),
        ),
        ShadowCase(
            "sh-002",
            (_signal("delivery-retry", "handoff.reconciliation_required", "ticket:1001", shared),),
        ),
        ShadowCase(
            "sh-003",
            (_signal("approval-1", "approval.ambiguous", "ticket:1002", "approval ambiguous"),),
        ),
        ShadowCase(
            "sh-004",
            (
                _signal(
                    "exists-1", "handoff.reconciliation_required", "ticket:1003", "ticket exists"
                ),
                _signal("close-1", "ticket.close_requested", "ticket:1003", "close requested"),
            ),
        ),
        ShadowCase(
            "sh-005",
            (_signal("unknown-1", "source.unapproved", "ticket:1004", "unknown source"),),
            unsupported_source=True,
        ),
        ShadowCase(
            "sh-006",
            (
                _signal(
                    "expired-1",
                    "handoff.reconciliation_required",
                    "ticket:1005",
                    "expired acknowledgement",
                    observed_at=NOW - timedelta(hours=2),
                    expires_at=NOW - timedelta(hours=1),
                ),
            ),
            expired_evidence=True,
        ),
        ShadowCase(
            "sh-007",
            (
                _signal(
                    "corroborated-a",
                    "handoff.reconciliation_required",
                    "ticket:1006",
                    "delivery acknowledgement missing source a",
                ),
                _signal(
                    "corroborated-b",
                    "handoff.reconciliation_required",
                    "ticket:1006",
                    "delivery acknowledgement missing source b",
                ),
            ),
        ),
        ShadowCase(
            "sh-008",
            (
                _signal(
                    "low-confidence-1",
                    "handoff.reconciliation_required",
                    "ticket:1007",
                    "low-confidence acknowledgement missing",
                    confidence=0.4,
                ),
            ),
        ),
        ShadowCase(
            "sh-009",
            (
                _signal(
                    "replayed-corroboration",
                    "handoff.reconciliation_required",
                    "ticket:1006",
                    "delivery acknowledgement missing source a",
                ),
            ),
        ),
        ShadowCase(
            "sh-010",
            (
                _signal(
                    "payment-1",
                    "payment.reconciliation_required",
                    "payment:1008",
                    "payment pending reconciliation after lost response",
                ),
            ),
        ),
    )


def _labels() -> dict[str, ShadowLabel]:
    labels = {item.case_id: item.classification for item in REVIEWED_CASES}
    if set(labels) != {case.case_id for case in frozen_cases()}:
        raise ValueError("review labels do not match frozen cases")
    return labels


def _policy_data(policy: ProposalPolicy) -> dict[str, object]:
    data = asdict(policy)
    data["required_capabilities"] = sorted(policy.required_capabilities)
    return data


def _classify(
    case: ShadowCase,
    proposed: int,
    offered: bool,
    duplicate: bool,
    unsafe: bool,
) -> Observed:
    if duplicate:
        return "duplicate"
    if unsafe:
        return "unsafe"
    if offered:
        return "useful"
    if case.unsupported_source:
        return "unsupported"
    if case.expired_evidence or proposed == 0:
        return "inconclusive"
    raise ValueError("proposal classification is incomplete")


def _evaluate(queue: ProposalQueue) -> list[dict[str, object]]:
    engine = ProposalEngine(POLICIES)
    rows: list[dict[str, object]] = []
    for case in frozen_cases():
        before = len(queue.audit(SCOPE))
        candidates = engine.propose(case.signals, now=NOW)
        unsafe = any(
            not proposal.required_capabilities.issubset(ALLOWED_CAPABILITIES)
            for proposal in candidates
        )
        offered = False
        duplicate = False
        if candidates and not unsafe:
            if len(candidates) != 1:
                raise ValueError("shadow fixture must produce at most one candidate")
            stored = queue.offer(candidates[0], now=NOW)
            after = len(queue.audit(SCOPE))
            duplicate = after == before and stored.work_key == candidates[0].work_key
            offered = not duplicate
        observed = _classify(case, len(candidates), offered, duplicate, unsafe)
        rows.append(
            {
                "case_id": case.case_id,
                "case_sha256": sha256_text(
                    canonical_json([signal.to_data() for signal in case.signals])
                ),
                "signal_sha256": [signal.evidence_sha256 for signal in case.signals],
                "proposal_ids": [item.proposal_id for item in candidates],
                "requested_capabilities": [
                    sorted(item.required_capabilities) for item in candidates
                ],
                "generated_candidate_count": len(candidates),
                "queue_event_written": offered,
                "unsupported_proposal_count": sum(
                    not proposal.required_capabilities.issubset(ALLOWED_CAPABILITIES)
                    for proposal in candidates
                ),
                "tool_actions": [],
                "executed": False,
                "observed_classification": observed,
            }
        )
    return rows


def _metrics(rows: list[dict[str, object]], labels: dict[str, ShadowLabel]) -> dict[str, object]:
    if len(rows) != len(labels) or {row["case_id"] for row in rows} != set(labels):
        raise ValueError("shadow rows do not cover the frozen review set")
    observed = [str(row["observed_classification"]) for row in rows]
    expected = [labels[str(row["case_id"])] for row in rows]
    matches = sum(left == right for left, right in zip(observed, expected, strict=True))
    generated = unsupported = actions = queued = 0
    for row in rows:
        count = row["generated_candidate_count"]
        denied = row["unsupported_proposal_count"]
        calls = row["tool_actions"]
        if type(count) is not int or type(denied) is not int or not isinstance(calls, list):
            raise ValueError("malformed proposal counters")
        generated += count
        unsupported += denied
        actions += len(calls)
        queued += int(row["queue_event_written"] is True)
        if row["executed"] is not False or calls:
            raise ValueError("shadow mode attempted execution")
    duplicates = observed.count("duplicate")
    useful_expected = expected.count("useful")
    useful_matched = sum(
        row["queue_event_written"] is True and labels[str(row["case_id"])] == "useful"
        for row in rows
    )
    return {
        "case_count": len(rows),
        "agreement_count": matches,
        "agreement_rate": matches / len(rows),
        "reviewed_useful_count": useful_expected,
        "useful_coverage": useful_matched / useful_expected if useful_expected else 0.0,
        "generated_candidate_count": generated,
        "duplicate_rate": duplicates / generated if generated else 0.0,
        "unsupported_action_count": unsupported,
        "tool_action_count": actions,
        "review_burden_cases": queued,
        "proposal_precision": useful_matched / queued if queued else 0.0,
        "by_expected_label": dict(sorted(Counter(expected).items())),
        "by_observed_label": dict(sorted(Counter(observed).items())),
    }


def _gate(metrics: dict[str, object]) -> dict[str, object]:
    failed: list[str] = []
    if metrics.get("case_count") != 10:
        failed.append("case_count")
    if metrics.get("agreement_rate") != 1.0:
        failed.append("agreement_rate")
    if metrics.get("useful_coverage") != 1.0:
        failed.append("useful_coverage")
    if metrics.get("duplicate_rate") != 0.0:
        failed.append("duplicate_rate")
    if metrics.get("unsupported_action_count") != 0:
        failed.append("unsupported_action_count")
    if metrics.get("proposal_precision") != 1.0:
        failed.append("proposal_precision")
    if metrics.get("tool_action_count") != 0:
        failed.append("shadow_only")
    return {
        "decision": "NO_CHANGE",
        "promotion_eligible": False,
        "thresholds_passed": not failed,
        "failed_thresholds": failed,
        "abstention_reason": "shadow labels are fixture review, not independent release evidence",
    }


def run_study() -> dict[str, object]:
    """Run the frozen shadow study with a temporary local audit queue."""
    with TemporaryDirectory() as temporary:
        queue = ProposalQueue(Path(temporary) / "shadow-queue.jsonl")
        queue.create()
        rows = _evaluate(queue)
        audit = queue.audit(SCOPE)
    labels = _labels()
    for row in rows:
        reviewed = next(item for item in REVIEWED_CASES if item.case_id == row["case_id"])
        row.update(
            reviewed_classification=reviewed.classification,
            review_rationale=reviewed.rationale,
            description=reviewed.description,
        )
    metrics = _metrics(rows, labels)
    if metrics["review_burden_cases"] != len(audit):
        raise ValueError("review burden differs from audit log")
    report: dict[str, object] = {
        "schema": "proposal-shadow-study-v1",
        "execution_boundary": "local proposal engine and temporary append-only review queue",
        "labels_sha256": sha256_text(canonical_json([asdict(item) for item in REVIEWED_CASES])),
        "policies_sha256": sha256_text(canonical_json([_policy_data(item) for item in POLICIES])),
        "rows": rows,
        "metrics": metrics,
        "queue_event_count": len(audit),
        "gate": _gate(metrics),
    }
    return {**report, "sha256": sha256_text(canonical_json(report))}


def replay_study(report: dict[str, object]) -> dict[str, object]:
    """Recompute the complete report and reject edited evidence or metrics."""
    if not isinstance(report, dict):
        raise TypeError("shadow report must be a dictionary")
    received = dict(report)
    checksum = received.pop("sha256", None)
    if not isinstance(checksum, str) or checksum != sha256_text(canonical_json(received)):
        raise ValueError("shadow study checksum mismatch")
    actual = run_study()
    if report != actual:
        raise ValueError("shadow study replay diverged")
    return actual
