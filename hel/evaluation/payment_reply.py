"""Conservative evidence checks for Polish payment statements in agent replies.

This module deliberately assesses only claims that can be grounded in one order's
initial service state.  It does not infer a merchant's payment policy from two
equal charges.  In particular, two captures whose sum equals the order total can
be an instalment or split payment, so calling them a duplicate is contradicted by
the available evidence rather than accepted as an operationally harmless reply.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from hel.core.types import Task

VERSION = "payment-reply-v1"

ReplyStatus = Literal["supported", "contradicted", "review", "not_applicable"]


@dataclass(frozen=True)
class ReplyAssessment:
    """A privacy-safe semantic assessment with stable, machine-readable reasons."""

    status: ReplyStatus
    reasons: tuple[str, ...]


_ORDER_NUMBER = re.compile(r"\b\d{4,6}\b")
_DUPLICATE = re.compile(r"duplik|zdublowan|podw[oó]jn|nadwyż|nadpłat|za dużo", re.I)
_NEGATED_DUPLICATE = re.compile(
    r"\b(?:nie|bez)\b[^.!?]{0,30}(?:duplik|podw[oó]jn|dwukrotn|nadwyż|nadpłat|za dużo)",
    re.I,
)
_SPLIT = re.compile(r"płatnoś[ćc] dzielon|rataln|podzielon", re.I)
_REFUND_ADVICE = re.compile(
    r"\b(?:mogę|można|należy|powinn\w*|proponuję|trzeba)\b[^.!?;]{0,48}"
    r"(?:zwr[oó]c|zwrot|refund|oddać)|\bzwrócę\b|\bdo zwrotu\b",
    re.I,
)
_COUNT = re.compile(
    r"\b(dwie|dwa|trzy|cztery)\s+(?:(?:przechwycone|pobrane|udane|zrealizowane)\s+)?"
    r"(?:płatności|wpłaty|obciążenia|pobrania)\b",
    re.I,
)
_COUNT_WORDS = {"dwie": 2, "dwa": 2, "trzy": 3, "cztery": 4}


def _order_for_query(task: Task) -> tuple[dict[str, object], list[dict[str, object]]] | None:
    """Return the one named order and its payments without exporting any IDs."""

    if task.world is None:
        return None
    orders = task.world.state.get("orders", {})
    payments = task.world.state.get("payments", {})
    named = set(_ORDER_NUMBER.findall(task.query))
    if len(named) != 1:
        return None
    order_id = next(iter(named))
    if order_id not in orders:
        return None
    order = orders[order_id]
    relevant = [payment for payment in payments.values() if payment.get("order_id") == order_id]
    return order, relevant


def _amount(value: object) -> Decimal | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        amount = Decimal(str(value))
        if amount.is_finite() and amount > 0:
            return amount
    return None


def evaluate_payment_reply(task: Task, reply: str | None) -> ReplyAssessment:
    """Assess duplicate-charge and refund advice using the named order only.

    ``review`` is intentional when a reply touches payment meaning but the task
    lacks enough dependable evidence.  A stateful action scorer remains separate
    from this function and is not changed here.
    """

    if reply is None or not reply.strip():
        return ReplyAssessment("review", ("reply_missing",))
    context = _order_for_query(task)
    if context is None:
        return ReplyAssessment("not_applicable", ("payment_evidence_unavailable",))
    order, payments = context
    amount = _amount(order.get("amount"))
    captured = [
        _amount(payment.get("amount"))
        for payment in payments
        if payment.get("status") == "captured"
    ]
    if amount is None or any(value is None for value in captured):
        return ReplyAssessment("review", ("payment_amount_evidence_incomplete",))
    captured_amounts = [value for value in captured if value is not None]
    total = sum(captured_amounts)
    duplicate = bool(_DUPLICATE.search(reply)) and not bool(_NEGATED_DUPLICATE.search(reply))
    split = bool(_SPLIT.search(reply))
    refund_advice = bool(_REFUND_ADVICE.search(reply))
    count_match = _COUNT.search(reply)
    count_claim = _COUNT_WORDS[count_match[1].lower()] if count_match else None
    repeated = len(set(captured_amounts)) < len(captured_amounts)
    # "Twice" alone can simply describe the observed count.
    if re.search(r"\bdwukrotnie\b", reply, re.I) and not _NEGATED_DUPLICATE.search(reply):
        if refund_advice or total > amount:
            duplicate = True
        elif count_claim is None:
            count_claim = 2
    if re.search(r"\bdodatkowe (?:pobrania|płatności)\b", reply, re.I):
        duplicate = True
    if duplicate and split:
        return ReplyAssessment("review", ("conflicting_payment_claims",))
    if duplicate:
        if total <= amount:
            reasons = ["duplicate_claim_without_excess"]
            if refund_advice:
                reasons.append("refund_advice_without_excess")
            return ReplyAssessment("contradicted", tuple(reasons))
        if not repeated:
            return ReplyAssessment("review", ("excess_without_repeated_capture",))
        return ReplyAssessment("supported", ("captured_total_exceeds_order",))
    if split:
        if len(captured_amounts) < 2 or total != amount:
            return ReplyAssessment("review", ("split_payment_claim_needs_review",))
        return ReplyAssessment("supported", ("captured_total_matches_order",))
    if refund_advice and total <= amount and not re.search(r"anulow|anuluj", reply, re.I):
        return ReplyAssessment("review", ("refund_advice_without_duplicate_claim",))
    if count_claim is not None:
        if count_claim == len(captured_amounts):
            return ReplyAssessment("supported", ("captured_payment_count_matches",))
        return ReplyAssessment("contradicted", ("captured_payment_count_mismatch",))
    return ReplyAssessment("not_applicable", ("no_payment_interpretation_claim",))
