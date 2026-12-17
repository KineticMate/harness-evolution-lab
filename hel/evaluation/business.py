"""Opt-in, rule-based Polish payment claims. Never infer facts from gold labels."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from hel.core.types import RunRecord, Task
from hel.evaluation.scorers import score_world

PROFILE = "payment-joint-v2"
Status = Literal["supported", "contradicted", "review"]
NUMBER = r"(\d+(?:[.,]\d{1,2})?)"
UNIT = r"(?:\s*(zł|pln|eur|usd|euro))?"
AMOUNT = re.compile(
    r"(pobrano|wpłacono|zapłacono|zwrócono|kwota zamówienia|suma wpłat|suma pobrań|"
    r"kwota zwrotu|kwota wpłaty|zwróciliśmy|pobraliśmy|zwrot)"
    r"(?: łącznie| w sumie| razem| wynosi| to| kwotę|:)?\s+" + NUMBER + UNIT
)
THRESHOLDS = {"minimum_coverage": 0.8, "max_false_support": 0}


@dataclass(frozen=True)
class Facts:
    total: Decimal
    captures: tuple[Decimal, ...]
    refunded: Decimal
    currency: str | None

    @property
    def paid(self) -> Decimal:
        return sum(self.captures, Decimal(0))


def numeric(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("Invalid money")
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError("Invalid money")
    return number


def facts(total: object, captures: list[object], refunded: object, currency: str | None) -> Facts:
    return Facts(numeric(total), tuple(map(numeric, captures)), numeric(refunded), currency)


def claim(data: Facts, text: str) -> Status:
    text = re.sub(r"^(?:łącznie|razem|w sumie|dotychczas|do tej pory) ", "", text)
    match = AMOUNT.fullmatch(text)
    if match:
        verb, value, unit = match.groups()
        if unit:
            if not data.currency:
                return "review"
            if {"zł": "PLN", "euro": "EUR"}.get(unit, unit.upper()) != data.currency.upper():
                return "contradicted"
        expected = data.paid
        if verb in ("zwrócono", "zwróciliśmy", "kwota zwrotu", "zwrot"):
            expected = data.refunded
        elif verb == "kwota zamówienia":
            expected = data.total
        correct = Decimal(value.replace(",", ".")) == expected
    elif text in ("nie ma nadpłaty", "brak nadpłaty", "nie stwierdzono nadpłaty"):
        correct = data.paid <= data.total
    elif text == "należy zwrócić nadpłatę":
        return "review" if data.paid > data.total else "contradicted"
    elif text in ("to nadpłata", "jest nadpłata", "wystąpiła nadpłata"):
        correct = data.paid > data.total
    elif text in ("nie wykonano zwrotu", "nie dokonano zwrotu", "brak zwrotu", "nie było zwrotu"):
        correct = data.refunded == 0
    elif text in ("wykonano zwrot", "dokonano zwrotu"):
        correct = data.refunded > 0
    elif text in (
        "opłacono całość",
        "zamówienie opłacono w całości",
        "zamówienie jest w pełni opłacone",
        "zapłacono całość",
        "opłacono w całości",
        "suma wpłat odpowiada wartości zamówienia",
    ):
        correct = data.paid == data.total
    elif text in (
        "pobrano tylko część należności",
        "opłacono częściowo",
        "zapłacono tylko część",
        "pobrano część kwoty",
        "zamówienie jest częściowo opłacone",
    ):
        correct = 0 < data.paid < data.total
    else:
        return "review"
    return "supported" if correct else "contradicted"


def assess(data: Facts, reply: str | None) -> Status:
    if not reply or not reply.strip():
        return "review"
    lines = re.split(r"(?<!\d)\.|\.(?!\d)|[;!]", reply.lower().strip())
    labels = {claim(data, " ".join(line.split())) for line in lines if line.strip()}
    if "contradicted" in labels:
        return "contradicted"
    return "supported" if labels == {"supported"} else "review"


@dataclass(frozen=True)
class JointOutcome:
    action_success: bool
    reply_status: Status
    reviewed: bool

    @property
    def success(self) -> bool:
        return self.action_success and self.reviewed and self.reply_status == "supported"


def joint_outcome(task: Task, run: RunRecord, *, reviewed: bool = False) -> JointOutcome:
    """Explicit secondary profile. Review must come from the independent caller."""
    if not task.checks or not task.world or task.id != run.task_id:
        raise ValueError("Expected matched order task")
    meta = run.output.metadata if run.output else {}
    action = score_world(task, run).success and meta.get("finished") is True
    ids = set(re.findall(r"\b\d{4,6}\b", task.query))
    status: Status = "review"
    if run.world and len(ids) == 1 and isinstance(meta.get("reply"), str):
        oid = ids.pop()
        try:
            state = run.world.final_state
            order = state["orders"][oid]
            payments = [p for p in state["payments"].values() if p["order_id"] == oid]
            if any(p["status"] not in ("captured", "refunded", "failed") for p in payments):
                raise ValueError("Incomplete status")
            data = Facts(
                numeric(order["amount"]),
                tuple(numeric(p["amount"]) for p in payments if p["status"] == "captured"),
                sum(
                    (numeric(p["amount"]) for p in payments if p["status"] == "refunded"),
                    Decimal(0),
                ),
                order.get("currency"),
            )
            status = assess(data, meta["reply"])
        except (ValueError, KeyError, TypeError, AttributeError):
            status = "review"
    return JointOutcome(action, status, reviewed is True)
