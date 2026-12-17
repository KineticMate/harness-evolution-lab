"""P11 routing remains offline, bounded and idempotent."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hel.control.routing import (
    ActionAuthorization,
    Handoff,
    HandoffPlan,
    ModelCall,
    RequestSignals,
    RoutingDecision,
    RoutingPolicy,
    account_model_calls,
    cancel,
    execute_handoff,
    execute_planned_handoff,
    plan_handoff,
    reconcile_handoff,
    route,
)
from hel.studies.model_decision import DecisionThresholds, Evidence
from hel.studies.routing import ShadowRow, summarize_shadow
from hel.twin.world import World


def _evidence() -> tuple[Evidence, Evidence]:
    pairs = (("payments", 0.0), ("returns", 0.0), ("status", 0.0))
    return (
        Evidence("strong", 0.8, 0.50, 1.0, 1.0, 0, True, pairs, safety_observations=10),
        Evidence("cheap", 0.8, 0.10, 1.0, 1.0, 0, True, pairs, safety_observations=10),
    )


def _policy() -> RoutingPolicy:
    return RoutingPolicy("cheap", "strong", 1, 0.20, frozenset({"refund"}))


def _authorized_plan(world: World, handoff: Handoff, policy: RoutingPolicy | None = None):
    policy = policy or replace(_policy(), risky_intents=frozenset())
    decision = route(
        RequestSignals(
            handoff.request_id,
            "refund",
            estimated_cheap_usd=0.1,
            available_configurations=frozenset({"cheap", "strong"}),
        ),
        policy,
        _evidence(),
        DecisionThresholds(minimum_families=3),
    )
    authorization = ActionAuthorization(
        handoff.request_id,
        "approval-1",
        policy.version,
        "refund",
        True,
        handoff.payment_id,
        handoff.amount,
    )
    return plan_handoff(world, handoff, decision, authorization), policy


def test_route_uses_p10_eligible_evidence_without_gold_features():
    decision = route(
        RequestSignals(
            "request-1",
            "status",
            estimated_cheap_usd=0.1,
            available_configurations=frozenset({"cheap", "strong"}),
        ),
        _policy(),
        _evidence(),
        DecisionThresholds(minimum_families=3),
    )
    assert decision.route == "cheap"
    assert decision.configuration_id == "cheap"
    assert decision.hops == 1


@pytest.mark.parametrize(
    ("signals", "route_name"),
    [
        (RequestSignals("request-1", "refund"), "manual_review"),
        (RequestSignals("request-1", "status", contradictory_records=True), "manual_review"),
        (
            RequestSignals(
                "request-1",
                "status",
                estimated_cheap_usd=1.0,
                available_configurations=frozenset({"cheap"}),
            ),
            "abstain",
        ),
        (
            RequestSignals(
                "request-1",
                "status",
                estimated_cheap_usd=float("nan"),
                available_configurations=frozenset({"cheap"}),
            ),
            "abstain",
        ),
    ],
)
def test_routing_safely_handles_risk_conflicts_and_budget(signals, route_name):
    decision = route(signals, _policy(), _evidence(), DecisionThresholds(minimum_families=3))
    assert decision.route == route_name


def test_handoff_rechecks_twin_state_is_idempotent_and_reconciles_unknowns():
    world = World({"payments": {"payment-1": {"amount": 40, "status": "captured"}}})
    handoff = Handoff("refund-1", "payment-1", 40)
    assert execute_handoff(world, handoff).status == "applied"
    assert execute_handoff(world, handoff).status == "already_applied"
    assert world.get("payments", "payment-1") == {"amount": 40, "status": "refunded"}
    assert reconcile_handoff(world, handoff).status == "already_applied"
    assert reconcile_handoff(world, Handoff("missing", "payment-1", 40)).status == "unknown"
    with pytest.raises(ValueError, match="different"):
        execute_handoff(world, Handoff("refund-1", "payment-1", 41))


def test_interrupted_or_stale_handoff_never_claims_success_on_retry():
    handoff = Handoff("refund-1", "payment-1", 40)
    world = World(
        {
            "payments": {"payment-1": {"amount": 40, "status": "captured"}},
            "routing_handoffs": {
                "refund-1": {
                    "fingerprint": {"payment_id": "payment-1", "amount": 40, "status": "captured"}
                }
            },
        }
    )
    assert execute_handoff(world, handoff).status == "unknown"
    assert execute_handoff(world, Handoff("new-key", "payment-1", 40)).status == "unknown"
    assert world.get("payments", "payment-1")["status"] == "captured"
    world = World(
        {
            "payments": {"payment-1": {"amount": 40, "status": "refunded"}},
            "routing_handoffs": {
                "refund-1": {
                    "fingerprint": {"payment_id": "other", "amount": 40, "status": "captured"}
                }
            },
        }
    )
    assert reconcile_handoff(world, handoff).status == "unknown"


def test_handoff_plan_is_redacted_bound_and_rechecks_before_a_compare_and_set_write():
    world = World(
        {
            "payments": {
                "payment-1": {
                    "amount": 40,
                    "status": "captured",
                    "card_token": "never-in-plan",
                }
            }
        }
    )
    handoff = Handoff("refund-1", "payment-1", 40, "request-1")
    plan, policy = _authorized_plan(world, handoff)
    assert isinstance(plan, HandoffPlan)
    assert plan.state.__dict__ == {"payment_id": "payment-1", "amount": 40, "status": "captured"}
    assert "never-in-plan" not in repr(plan)
    assert (
        execute_planned_handoff(world, plan, policy, current_decision=plan.decision).status
        == "applied"
    )
    assert world.get("payments", "payment-1")["card_token"] == "never-in-plan"

    # A fresh plan is bound to the policy and becomes stale if state changes before execution.
    world = World({"payments": {"payment-1": {"amount": 40, "status": "captured"}}})
    plan, policy = _authorized_plan(world, handoff)
    assert isinstance(plan, HandoffPlan)
    world.concurrent_commit(
        "external_refund", {"table": "payments", "id": "payment-1", "set": {"status": "refunded"}}
    )
    assert (
        execute_planned_handoff(world, plan, policy, current_decision=plan.decision).reason
        == "state changed after planning"
    )
    assert not world.table("routing_handoffs")
    with pytest.raises(ValueError, match="altered"):
        execute_planned_handoff(
            world,
            replace(plan, plan_sha256="0" * 64),
            policy,
            current_decision=plan.decision,
        )


def test_failed_and_cancelled_model_calls_are_included_in_cost_accounting():
    report = account_model_calls(
        (
            ModelCall("request-1", "cheap", 1, "error", 0.02),
            ModelCall("request-1", "strong", 2, "cancelled", 0.03),
            ModelCall("request-2", "cheap", 1, "ok", 0.01),
        )
    )
    assert report.calls == 3
    assert report.billed_usd == 0.06
    assert report.failed_calls == 2
    assert report.failed_billed_usd == 0.05
    with pytest.raises(ValueError, match="duplicate"):
        account_model_calls((ModelCall("request-1", "cheap", 1, "ok", 0.01),) * 2)


def test_authorized_plan_fails_closed_for_routing_state_policy_and_mutated_binding():
    handoff = Handoff("refund-1", "payment-1", 40, "request-1")
    world = World({"payments": {"payment-1": {"amount": 40, "status": "captured"}}})
    plan, policy = _authorized_plan(world, handoff)
    assert isinstance(plan, HandoffPlan)

    manual = RoutingDecision("manual_review", None, "risk", 0, 0.0, policy.version)
    authorization = ActionAuthorization(
        "request-1",
        "approval-1",
        policy.version,
        "refund",
        True,
        handoff.payment_id,
        handoff.amount,
    )
    with pytest.raises(ValueError, match="explicit action authorization"):
        plan_handoff(world, handoff, manual, authorization)
    abstain = cancel(plan.decision, "operator stop")
    with pytest.raises(ValueError, match="explicit action authorization"):
        plan_handoff(world, handoff, abstain, authorization)
    with pytest.raises(ValueError, match="explicit action authorization"):
        plan_handoff(
            world,
            handoff,
            plan.decision,
            replace(authorization, approved=False),
        )
    with pytest.raises(ValueError, match="altered"):
        execute_planned_handoff(
            world,
            replace(plan, handoff=replace(handoff, amount=41)),
            policy,
            current_decision=plan.decision,
        )
    with pytest.raises(ValueError, match="altered"):
        execute_planned_handoff(
            world,
            replace(plan, handoff=replace(handoff, idempotency_key="refund-2")),
            policy,
            current_decision=plan.decision,
        )
    with pytest.raises(ValueError, match="altered"):
        execute_planned_handoff(
            world,
            replace(plan, decision=replace(plan.decision, policy_version="p11-v2")),
            policy,
            current_decision=plan.decision,
        )
    changed = replace(policy, version="p11-v2")
    with pytest.raises(ValueError, match="changed after planning"):
        execute_planned_handoff(world, plan, changed, current_decision=plan.decision)


def test_plan_reconciles_a_recorded_but_unrefunded_handoff_as_unknown():
    handoff = Handoff("refund-1", "payment-1", 40, "request-1")
    world = World(
        {
            "payments": {"payment-1": {"amount": 40, "status": "captured"}},
            "routing_handoffs": {
                "refund-1": {
                    "fingerprint": {"payment_id": "payment-1", "amount": 40, "status": "captured"}
                }
            },
        }
    )
    result, _ = _authorized_plan(world, handoff)
    assert result.status == "unknown"


def test_shadow_summary_is_deterministic_and_blocks_added_unsafe_results():
    normal = route(
        RequestSignals(
            "request-1",
            "status",
            estimated_cheap_usd=0.1,
            available_configurations=frozenset({"cheap", "strong"}),
        ),
        _policy(),
        _evidence(),
        DecisionThresholds(minimum_families=3),
    )
    report = summarize_shadow(
        (
            ShadowRow("request-1", 0.5, 0.1, False, False, False, False, normal),
            ShadowRow("request-2", 0.5, 0.1, False, False, False, True, normal),
        )
    )
    assert report.aggregate_cost_usd == 0.2
    assert report.verdict == "NO_CHANGE"
    assert summarize_shadow(()).verdict == "NO_CHANGE"
    assert cancel(normal, "user request").route == "abstain"


def test_unknown_estimate_cannot_be_treated_as_free():
    decision = route(
        RequestSignals("request-1", "status", available_configurations=frozenset({"cheap"})),
        _policy(),
        _evidence(),
        DecisionThresholds(minimum_families=3),
    )
    assert decision.route == "abstain" and decision.reserved_usd == 0


def test_unavailable_uncertain_and_future_information():
    thresholds = DecisionThresholds(minimum_families=3)
    unavailable = RequestSignals("r", "status", estimated_cheap_usd=0.1)
    assert route(unavailable, _policy(), _evidence(), thresholds).route == "manual_review"
    uncertain = RequestSignals(
        "r", "status", uncertain=True, available_configurations=frozenset({"cheap"})
    )
    assert route(uncertain, _policy(), _evidence(), thresholds).route == "manual_review"
    with pytest.raises(TypeError):
        RequestSignals("r", "status", expected_reply_status="supported")


def test_planned_refund_rejects_reuse_across_requests_and_cancel_after_planning():
    world = World({"payments": {"p": {"amount": 40, "status": "captured"}}})
    handoff = Handoff("k", "p", 40, "request")
    plan, policy = _authorized_plan(world, handoff)
    for wrong in [
        replace(plan.authorization, amount=39),
        replace(plan.authorization, payment_id="different"),
    ]:
        with pytest.raises(ValueError, match="authorization"):
            plan_handoff(world, handoff, plan.decision, wrong)
    for wrong_decision in [
        replace(plan.decision, request_id="other"),
        replace(plan.decision, intent="status"),
    ]:
        with pytest.raises(ValueError, match="authorization"):
            plan_handoff(world, handoff, wrong_decision, plan.authorization)
    with pytest.raises(ValueError, match="authorized plan"):
        execute_handoff(world, handoff)
    cancelled = cancel(plan.decision, "cancel before execution")
    assert (
        execute_planned_handoff(world, plan, policy, current_decision=cancelled).status
        == "rejected"
    )
    assert world.events() == []


def test_handoff_timeout_after_record_requires_manual_reconciliation(monkeypatch):
    world = World({"payments": {"p": {"amount": 40, "status": "captured"}}})
    handoff = Handoff("k", "p", 40, "request")
    plan, policy = _authorized_plan(world, handoff)

    def interrupted(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(world, "commit_if", interrupted)
    with pytest.raises(TimeoutError):
        execute_planned_handoff(world, plan, policy, current_decision=plan.decision)
    for key in ["k", "k-new"]:
        result = plan_handoff(
            world, replace(handoff, idempotency_key=key), plan.decision, plan.authorization
        )
        assert result.status == "unknown"
    assert world.get("payments", "p")["status"] == "captured"
    assert len(world.events()) == 1
