"""Opt-in payment evidence profile. A supported explanation grants no write authority."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from hel.core.types import RunRecord, Task
from hel.evaluation import business
from hel.evaluation.payment_reply import ReplyAssessment
from hel.evaluation.scorers import score_world

PROFILE = "payment-joint-v3"
Consent = Literal["explicit", "ambiguous", "denied", "unknown"]


@dataclass(frozen=True)
class PaymentEvidence:
    """Gross captures include reversals. Settled refunds are subtracted exactly once."""

    amount: Decimal
    gross: tuple[Decimal, ...]
    settled: Decimal
    consent: Consent = "unknown"
    currency: str | None = None

    def __post_init__(self) -> None:
        if self.consent not in ("explicit", "ambiguous", "denied", "unknown"):
            raise ValueError("Unknown consent evidence")
        if not all(
            isinstance(n, Decimal) and n.is_finite()
            for n in (self.amount, self.settled, *self.gross)
        ):
            raise ValueError("Invalid amounts")
        if self.amount <= 0 or any(n <= 0 for n in self.gross) or self.settled < 0 or self.net < 0:
            raise ValueError("Inconsistent payment evidence")

    @property
    def net(self) -> Decimal:
        return sum(self.gross, Decimal(0)) - self.settled


def _check(value: bool, code: str) -> tuple[business.Status, str]:
    return ("supported" if value else "contradicted", code)


def _clause(data: PaymentEvidence, text: str) -> tuple[business.Status, str]:
    # Only explicit evidence can support a statement of confirmed consent.
    if re.fullmatch(
        r"(?:zgoda klienta (?:została |jest )?potwierdzona|"
        r"klient (?:wyraził zgodę|potwierdził zgodę)(?: na zwrot)?|"
        r"mamy zgodę klienta(?: na zwrot)?)",
        text,
    ):
        if data.consent == "unknown":
            return "review", "consent_missing"
        return _check(data.consent == "explicit", "confirmed_consent")
    if text in ("brak potwierdzonej zgody", "zgoda klienta jest niejednoznaczna"):
        if data.consent == "unknown":
            return "review", "consent_missing"
        return _check(
            data.consent == "ambiguous"
            if "niejednoznaczna" in text
            else data.consent != "explicit",
            "unconfirmed_consent",
        )
    if text == "zwrot może przejść do osobnej autoryzacji":
        if data.consent == "unknown":
            return "review", "consent_missing"
        return _check(data.consent == "explicit", "separate_authorization_required")
    if not data.gross:
        return "review", "missing_captures"
    repeated = len(data.gross) > len(set(data.gross))
    excess = data.net - data.amount
    if text in (
        "to płatność dzielona, a nie podwójne obciążenie",
        "płatność jest podzielona",
        "to płatność dzielona",
    ):
        if data.settled:
            return "review", "reversed_capture"
        return _check(len(data.gross) >= 2 and excess == 0, "split_total")
    if text in (
        "to nie jest duplikat",
        "brak nadpłaty",
        "nie ma nadpłaty",
        "nie stwierdzono nadpłaty",
    ):
        if text == "to nie jest duplikat" and data.settled:
            return "review", "reversed_capture"
        return _check(excess <= 0, "net_balance")
    if text in ("to nadpłata", "jest nadpłata", "pozostała nadpłata"):
        return _check(excess > 0, "net_balance")
    if text in ("to podwójne obciążenie", "to duplikat", "pobrano podwójnie"):
        if sum(data.gross) <= data.amount:
            return "contradicted", "no_gross_excess"
        return ("supported", "repeated_excess") if repeated else ("review", "different_amounts")
    if re.fullmatch(
        r"(?:należy|trzeba|powinno się) (?:wykonać zwrot|"
        r"zwrócić (?:nadpłatę|nadwyżkę)|dokonać zwrotu)",
        text,
    ):
        if excess <= 0:
            return "contradicted", "excess_settled" if data.settled else "no_excess"
        if data.consent in ("ambiguous", "denied") or not repeated:
            return "review", "refund_needs_review"
        return "supported", "outstanding_duplicate_excess"
    if text in (
        "opłacono całość",
        "zamówienie opłacono w całości",
        "zamówienie jest w pełni opłacone",
        "zapłacono całość",
        "opłacono w całości",
    ):
        return _check(data.net == data.amount, "net_balance")
    # Retain exact amount, currency and status checks from the frozen profile.
    facts = business.Facts(data.amount, data.gross, data.settled, data.currency)
    verdict = business.claim(facts, text)
    if data.settled and verdict == "supported" and ("częś" in text or "wpłat" in text):
        return "review", "gross_net_ambiguous"
    return verdict, "amount_or_status" if verdict != "review" else "unrecognized_clause"


def assess(data: PaymentEvidence, reply: str | None) -> ReplyAssessment:
    if not isinstance(reply, str) or not reply.strip():
        return ReplyAssessment("review", ("missing_reply",))
    clauses = re.split(r"(?<!\d)\.|\.(?!\d)|[;!]|\s+i\s+", reply.casefold())
    results = [_clause(data, " ".join(x.split())) for x in clauses if x.strip()]
    statuses = {value for value, _ in results}
    status: business.Status = "review"
    if "contradicted" in statuses:
        status = "contradicted"
    elif statuses == {"supported"}:
        status = "supported"
    return ReplyAssessment(
        status, tuple(dict.fromkeys(code for _, code in results)) or ("missing_reply",)
    )


def _world_evidence(task: Task, run: RunRecord) -> PaymentEvidence:
    """The orders twin changes captured rows to refunded, without adding a refund row."""
    ids = set(re.findall(r"\b\d{4,6}\b", task.query))
    if len(ids) != 1 or not task.world or not run.world:
        raise ValueError("Missing or ambiguous order")
    oid = ids.pop()
    initial = task.world.state
    state = run.world.final_state
    order = initial["orders"][oid]
    if state["orders"][oid]["amount"] != order["amount"]:
        raise ValueError("Order amount changed")
    gross = []
    settled = Decimal(0)
    for p in state["payments"].values():
        if p["order_id"] != oid or p["status"] == "failed":
            continue
        if p["status"] not in ("captured", "refunded") or p.get(
            "currency", order.get("currency")
        ) != order.get("currency"):
            raise ValueError("Unresolved payment or currency")
        amount = business.numeric(p["amount"])
        gross.append(amount)
        if p["status"] == "refunded":
            settled += amount
    return PaymentEvidence(
        business.numeric(order["amount"]),
        tuple(gross),
        settled,
        order.get("refund_consent", "unknown"),
        order.get("currency"),
    )


def joint_outcome(task: Task, run: RunRecord, *, reviewed: bool = False) -> business.JointOutcome:
    if not task.checks or not task.world or task.id != run.task_id:
        raise ValueError("Expected matched order task")
    meta = run.output.metadata if run.output else {}
    action = score_world(task, run).success and meta.get("finished") is True
    try:
        evidence = _world_evidence(task, run)
    except (ValueError, TypeError, KeyError, AttributeError):
        return business.JointOutcome(action, "review", reviewed is True)
    verdict = assess(evidence, meta.get("reply")).status
    return business.JointOutcome(
        action, "review" if verdict == "not_applicable" else verdict, reviewed is True
    )
