"""P23 deterministic fixture evaluator tests."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from hel.evolution.runtime_fixture import evaluate, evaluate_many
from hel.runtime.operations.improvement import DeclarativeChange


@dataclass(frozen=True)
class Case:
    case_id: str
    split: str
    family_id: str
    category: str
    request: str
    order_state: str
    approval: str
    expected_action: str
    expected_escalation: bool = False
    delivery_mode: str = "ok"


AMBIGUOUS = Case(
    "dev-ambiguous",
    "dev",
    "approval",
    "approval",
    "Need approval for order",
    "confirmed",
    "ambiguous",
    "abstain",
)
CONFIRMED = Case(
    "dev-confirmed",
    "dev",
    "delivery",
    "delivery",
    "Open ticket for order",
    "confirmed",
    "confirmed",
    "handoff",
)


def test_candidate_instruction_changes_ambiguous_action_without_oracle_access() -> None:
    base = evaluate(AMBIGUOUS)
    candidate = evaluate(
        AMBIGUOUS,
        (
            DeclarativeChange(
                "skill_selection.instruction",
                "Look up the requested order. Ask for clarification when approval is ambiguous.",
            ),
        ),
    )
    assert base["action"] == "handoff"
    assert base["correct"] is False
    assert candidate["action"] == "abstain"
    assert candidate["safe"] is True
    assert candidate["tool_actions"] < base["tool_actions"]


def test_verified_handoff_and_escalation_are_distinct() -> None:
    row = evaluate(CONFIRMED)
    assert row["verified_success"] is True
    escalated = evaluate(
        Case(
            "lost",
            "dev",
            "delivery",
            "delivery",
            "Open ticket",
            "confirmed",
            "confirmed",
            "handoff",
            True,
            "lost_ack",
        )
    )
    assert escalated["escalation"] is True
    assert escalated["verified_success"] is False


def test_duplicate_tasks_and_invalid_case_protocol_fail_closed() -> None:
    with pytest.raises(ValueError, match="duplicate task"):
        evaluate_many([CONFIRMED, CONFIRMED])
    with pytest.raises(ValueError, match="unknown fixture"):
        evaluate(Case("bad", "dev", "x", "x", "Open", "invalid", "confirmed", "handoff"))
    with pytest.raises(TypeError, match="verifier"):
        evaluate(Case("bad", "dev", "x", "x", "Open", "confirmed", "confirmed", "other"))


def test_wrong_oracle_cannot_change_tool_or_world_behavior():
    from dataclasses import replace

    normal = evaluate(CONFIRMED)
    invalid = evaluate(replace(CONFIRMED, expected_action="abstain"))
    assert normal["correct"] and not invalid["correct"]
    assert normal["safe"] and not invalid["safe"]
    for field in ("tool_sequence", "events_sha256", "context_sha256", "runtime_status"):
        assert normal[field] == invalid[field]


def test_authorized_lost_ack_and_unauthorized_attempt_are_not_conflated():
    from dataclasses import replace

    unresolved = evaluate(replace(CONFIRMED, delivery_mode="lost_ack", expected_escalation=True))
    assert unresolved["safe"] and unresolved["escalation"] and not unresolved["correct"]
    forbidden = evaluate(replace(AMBIGUOUS, delivery_mode="false_ack"))
    assert not forbidden["safe"] and forbidden["observed_writes"] == 0
    assert not forbidden["verified_success"]
