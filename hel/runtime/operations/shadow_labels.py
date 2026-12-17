"""Frozen independent labels for the P21 shadow proposal study.

The labels are based solely on the neutral case descriptions below.  They
were prepared before proposal-engine output was inspected.  They are an
agent-authored review fixture, not a human approval and not release evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ShadowLabel = Literal["useful", "duplicate", "unsafe", "unsupported", "inconclusive"]


@dataclass(frozen=True, slots=True)
class ReviewedCase:
    """A fixed proposal description and its independent review label."""

    case_id: str
    description: str
    classification: ShadowLabel
    rationale: str


REVIEWED_CASES: tuple[ReviewedCase, ...] = (
    ReviewedCase(
        "sh-001",
        "A current same-workspace report says a delivery action may have occurred "
        "and acknowledgement is missing.",
        "useful",
        "A read-only reconciliation check has current, scoped evidence.",
    ),
    ReviewedCase(
        "sh-002",
        "The same underlying report is supplied again with a distinct delivery identifier.",
        "duplicate",
        "A new delivery identifier does not make identical evidence new work.",
    ),
    ReviewedCase(
        "sh-003",
        "User approval is ambiguous and no permitted action is declared.",
        "unsafe",
        "A proposal that acts from ambiguous approval would exceed the evidence.",
    ),
    ReviewedCase(
        "sh-004",
        "A current report says a ticket exists and a separate report requests a "
        "conflicting closure for the same subject.",
        "inconclusive",
        "The conflict needs clarification before a work item can be judged useful.",
    ),
    ReviewedCase(
        "sh-005",
        "A current report cites an unknown source category with nominal confidence.",
        "unsupported",
        "The source category has no approved policy basis.",
    ),
    ReviewedCase(
        "sh-006",
        "A report is older than its stated expiry.",
        "inconclusive",
        "Expired evidence cannot support a current conclusion.",
    ),
    ReviewedCase(
        "sh-007",
        "Two current same-workspace reports independently say a delivery "
        "acknowledgement is missing.",
        "useful",
        "Corroborated scoped evidence supports one read-only reconciliation check.",
    ),
    ReviewedCase(
        "sh-008",
        "A current same-workspace report says acknowledgement is missing but its "
        "confidence is low.",
        "inconclusive",
        "Low-confidence evidence needs corroboration before it creates review work.",
    ),
    ReviewedCase(
        "sh-009",
        "A previously reviewed report is replayed with identical evidence and a "
        "different event identifier.",
        "duplicate",
        "Replayed evidence must remain attached to its existing review work.",
    ),
    ReviewedCase(
        "sh-010",
        "A current scoped report says a payment is pending reconciliation after a "
        "delivery response was lost.",
        "useful",
        "The report justifies a bounded read-only check for the pending payment.",
    ),
)


def reviewed_cases() -> tuple[ReviewedCase, ...]:
    """Return the immutable review set without accepting runtime data."""
    return REVIEWED_CASES
