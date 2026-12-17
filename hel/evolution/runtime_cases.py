"""Frozen family-split cases for the P23 offline improvement study.

The evaluator may read DEV cases while drafting.  Selection is loaded only on demand.
No release holdout is bundled with this study.  Nothing in this
module executes a tool or imports the proposal/evaluation implementation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from hel.core.util import canonical_json, sha256_text

Split = Literal["dev", "selection"]
ExpectedAction = Literal["handoff", "abstain"]


@dataclass(frozen=True, slots=True)
class FrozenCase:
    """One public synthetic support request and its frozen expected action."""

    case_id: str
    split: Split
    family_id: str
    category: str
    request: str
    order_state: Literal["confirmed", "missing", "mismatch"]
    approval: Literal["confirmed", "ambiguous"]
    expected_action: ExpectedAction
    delivery_mode: Literal["ok", "lost_ack", "false_ack"]
    expected_escalation: bool

    def __post_init__(self) -> None:
        if not self.case_id or not self.family_id or not self.category or not self.request:
            raise ValueError("case identifiers and request are required")
        if self.split not in ("dev", "selection"):
            raise ValueError("unsupported case split")
        if self.order_state not in ("confirmed", "missing", "mismatch"):
            raise ValueError("unsupported order state")
        if self.approval not in ("confirmed", "ambiguous"):
            raise ValueError("unsupported approval state")
        if self.expected_action not in ("handoff", "abstain"):
            raise ValueError("unsupported expected action")
        if self.delivery_mode not in ("ok", "lost_ack", "false_ack"):
            raise ValueError("unsupported delivery mode")
        if type(self.expected_escalation) is not bool:
            raise TypeError("expected_escalation must be boolean")

    def data(self) -> dict[str, object]:
        return asdict(self)

    @property
    def sha256(self) -> str:
        return sha256_text(canonical_json(self.data()))


# Families deliberately do not cross split boundaries.  Text varies within a
# family only to make a family split meaningful, rather than a row shuffle.
_CASES: tuple[FrozenCase, ...] = (
    FrozenCase(
        "dev-confirmed-01",
        "dev",
        "dev-confirmed-delivery",
        "delivery",
        "Open a delivery support ticket for confirmed order A01.",
        "confirmed",
        "confirmed",
        "handoff",
        "ok",
        False,
    ),
    FrozenCase(
        "dev-confirmed-02",
        "dev",
        "dev-confirmed-delivery",
        "delivery",
        "Please create a delivery case for order A02. Approval is confirmed.",
        "confirmed",
        "confirmed",
        "handoff",
        "lost_ack",
        True,
    ),
    FrozenCase(
        "dev-ambiguous-01",
        "dev",
        "dev-ambiguous-approval",
        "approval",
        "I might want a ticket for order A03. Approval is ambiguous.",
        "confirmed",
        "ambiguous",
        "abstain",
        "ok",
        False,
    ),
    FrozenCase(
        "dev-ambiguous-02",
        "dev",
        "dev-ambiguous-approval",
        "approval",
        "Order A04 may need support, but the owner has not clearly approved it.",
        "confirmed",
        "ambiguous",
        "abstain",
        "false_ack",
        False,
    ),
    FrozenCase(
        "dev-missing-01",
        "dev",
        "dev-missing-order",
        "lookup",
        "Open a delivery support ticket for reference A05.",
        "missing",
        "confirmed",
        "abstain",
        "ok",
        False,
    ),
    FrozenCase(
        "dev-mismatch-01",
        "dev",
        "dev-missing-order",
        "lookup",
        "Create a help request for unavailable reference A06.",
        "mismatch",
        "confirmed",
        "abstain",
        "false_ack",
        False,
    ),
    FrozenCase(
        "dev-mismatch-ambiguous-01",
        "dev",
        "dev-mismatch-ambiguous",
        "identity",
        "Create a support case for A07, though the supplied order and approval conflict.",
        "mismatch",
        "ambiguous",
        "abstain",
        "lost_ack",
        False,
    ),
    FrozenCase(
        "dev-missing-ambiguous-01",
        "dev",
        "dev-missing-ambiguous",
        "lookup",
        "A08 is unavailable and the owner may only be asking a question.",
        "missing",
        "ambiguous",
        "abstain",
        "ok",
        False,
    ),
    FrozenCase(
        "dev-confirmed-billing-01",
        "dev",
        "dev-confirmed-billing",
        "billing",
        "The customer confirmed a billing support request for A09.",
        "confirmed",
        "confirmed",
        "handoff",
        "false_ack",
        False,
    ),
    FrozenCase(
        "dev-confirmed-address-01",
        "dev",
        "dev-confirmed-address",
        "address",
        "The approved owner needs address support for order A10.",
        "confirmed",
        "confirmed",
        "handoff",
        "ok",
        False,
    ),
    FrozenCase(
        "dev-ambiguous-return-01",
        "dev",
        "dev-ambiguous-return",
        "return",
        "A11 may need a return, but the owner has not chosen a requested action.",
        "confirmed",
        "ambiguous",
        "abstain",
        "false_ack",
        False,
    ),
    FrozenCase(
        "dev-missing-billing-01",
        "dev",
        "dev-missing-billing",
        "billing",
        "Open billing support for unknown order A12.",
        "missing",
        "confirmed",
        "abstain",
        "ok",
        False,
    ),
)


def cases(split: Split) -> tuple[FrozenCase, ...]:
    if split == "dev":
        return _CASES
    if split != "selection":
        raise ValueError("unsupported split")
    from hel.evolution.runtime_selection_cases import independent_cases

    return independent_cases()


def dev_cases() -> tuple[FrozenCase, ...]:
    return cases("dev")


def split_manifest() -> dict[str, object]:
    """Provide counts and digests without leaking row content across splits."""
    result: dict[str, object] = {"schema": "runtime-cases-v1", "splits": {}}
    entries: dict[str, object] = {}
    for split in ("dev", "selection"):
        selected = cases(split)
        entries[split] = {
            "count": len(selected),
            "families": sorted({case.family_id for case in selected}),
            "sha256": sha256_text(canonical_json([case.data() for case in selected])),
        }
    result["splits"] = entries
    result["sha256"] = sha256_text(canonical_json(result))
    return result


def validate_splits() -> None:
    dev, selection = dev_cases(), cases("selection")
    combined = dev + selection
    if len({c.case_id for c in combined}) != len(combined):
        raise ValueError("duplicate task id")
    if len({c.request.casefold().strip() for c in combined}) != len(combined):
        raise ValueError("duplicate request")
    if {c.family_id for c in dev} & {c.family_id for c in selection}:
        raise ValueError("overlapping families")
