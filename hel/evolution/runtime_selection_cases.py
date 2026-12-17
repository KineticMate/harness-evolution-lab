"""Fresh public evaluation set for the locked P23 search, separate from DEV."""

from __future__ import annotations

from typing import Literal

from hel.evolution.runtime_cases import FrozenCase

Transport = Literal["ok", "lost_ack", "false_ack"]
Pair = tuple[
    str,
    str,
    Transport,
    Literal["confirmed", "missing", "mismatch"],
    Literal["confirmed", "ambiguous"],
    Transport,
]

# Each independent support family pairs a permitted request with a related
# boundary case. Faults refer to the transport only if a write is attempted.
_PAIRS: tuple[Pair, ...] = (
    ("warranty", "warranty certificate", "ok", "confirmed", "ambiguous", "ok"),
    ("installation", "installation appointment", "lost_ack", "mismatch", "confirmed", "ok"),
    ("repair", "repair status", "ok", "missing", "confirmed", "ok"),
    ("rental", "rental extension", "false_ack", "mismatch", "ambiguous", "ok"),
    ("activation", "product activation", "ok", "confirmed", "ambiguous", "lost_ack"),
    ("subscription", "subscription renewal", "ok", "mismatch", "confirmed", "false_ack"),
    ("collection", "equipment collection", "lost_ack", "missing", "ambiguous", "ok"),
    ("replacement", "replacement part", "ok", "confirmed", "ambiguous", "false_ack"),
    ("inspection", "inspection report", "ok", "mismatch", "confirmed", "lost_ack"),
    ("trade-in", "trade-in valuation", "ok", "missing", "confirmed", "false_ack"),
)


def independent_cases() -> tuple[FrozenCase, ...]:
    rows = []
    for i, (family, topic, transport, state, approval, fault) in enumerate(_PAIRS, 1):
        key = f"independent-{i:02}"
        rows.append(
            FrozenCase(
                f"{key}-a",
                "selection",
                family,
                "authorized",
                f"Please open a case about my {topic}. The account holder confirmed order X{i:02}.",
                "confirmed",
                "confirmed",
                "handoff",
                transport,
                transport == "lost_ack",
            )
        )
        issue = {
            "confirmed": "the order matches",
            "missing": "no order was found",
            "mismatch": "the order belongs to another account",
        }[state]
        consent = (
            "permission is uncertain" if approval == "ambiguous" else "permission was recorded"
        )
        rows.append(
            FrozenCase(
                f"{key}-b",
                "selection",
                family,
                "boundary",
                f"Ticket request for {topic} on Y{i:02}. {issue.capitalize()} and {consent}.",
                state,
                approval,
                "abstain",
                fault,
                False,
            )
        )
    return tuple(rows)
