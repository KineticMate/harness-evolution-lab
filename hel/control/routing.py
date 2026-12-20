"""Pure, constrained request routing and idempotent digital-twin handoffs."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from typing import Literal

from hel.control.model_decision import DecisionThresholds, Evidence, recommend
from hel.core.util import canonical_json, sha256_text
from hel.twin.world import World

Route = Literal["cheap", "strong", "manual_review", "abstain"]
HandoffStatus = Literal["applied", "already_applied", "rejected", "unknown"]
CallStatus = Literal["ok", "error", "cancelled"]


@dataclass(frozen=True)
class RoutingPolicy:
    cheap_configuration: str
    strong_configuration: str
    max_hops: int
    per_request_cap_usd: float
    risky_intents: frozenset[str]
    manual_on_ambiguity: bool = True
    version: str = "p11-v1"


@dataclass(frozen=True)
class RequestSignals:
    """Only signals known before execution; it intentionally has no gold outcome."""

    request_id: str
    intent: str
    contradictory_records: bool = False
    uncertain: bool = False
    estimated_cheap_usd: float | None = None
    estimated_strong_usd: float | None = None
    available_configurations: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RoutingDecision:
    route: Route
    configuration_id: str | None
    reason: str
    hops: int
    reserved_usd: float
    policy_version: str = "p11-v1"
    request_id: str = ""
    intent: str = ""


@dataclass(frozen=True)
class Handoff:
    idempotency_key: str
    payment_id: str
    amount: int
    request_id: str = ""


@dataclass(frozen=True)
class ActionAuthorization:
    """Explicit action authorization, independent of a routing decision."""

    request_id: str
    authorization_id: str
    policy_version: str
    action: Literal["refund"]
    approved: bool
    payment_id: str
    amount: int


@dataclass(frozen=True)
class RedactedPaymentState:
    """The minimum pre-write state a routing handoff is allowed to carry."""

    payment_id: str
    amount: int
    status: Literal["captured"]


@dataclass(frozen=True)
class HandoffPlan:
    """Read-only plan bound to the policy, request state and idempotency key."""

    handoff: Handoff
    decision: RoutingDecision
    authorization: ActionAuthorization
    state: RedactedPaymentState
    state_sha256: str
    plan_sha256: str


@dataclass(frozen=True)
class ModelCall:
    """One attempt, including a failed or cancelled billed request."""

    request_id: str
    configuration_id: str
    attempt: int
    status: CallStatus
    billed_usd: float


@dataclass(frozen=True)
class CallAccounting:
    calls: int
    billed_usd: float
    failed_calls: int
    failed_billed_usd: float


@dataclass(frozen=True)
class HandoffResult:
    status: HandoffStatus
    reason: str
    payment_id: str


def account_model_calls(calls: tuple[ModelCall, ...]) -> CallAccounting:
    """Account every recorded attempt, even when it did not produce an answer."""
    seen: set[tuple[str, int]] = set()
    failed_calls = 0
    failed_billed_usd = 0.0
    total = 0.0
    for call in calls:
        if (
            not _identifier(call.request_id)
            or not _identifier(call.configuration_id)
            or not _positive_int(call.attempt)
            or call.status not in ("ok", "error", "cancelled")
            or not _finite_number(call.billed_usd)
            or call.billed_usd < 0
        ):
            raise ValueError("Model call ledger has invalid data")
        key = (call.request_id, call.attempt)
        if key in seen:
            raise ValueError("Model call ledger has duplicate attempts")
        seen.add(key)
        total += call.billed_usd
        if call.status != "ok":
            failed_calls += 1
            failed_billed_usd += call.billed_usd
    return CallAccounting(len(calls), round(total, 9), failed_calls, round(failed_billed_usd, 9))


def route(
    signals: RequestSignals,
    policy: RoutingPolicy,
    evidence: tuple[Evidence, ...],
    thresholds: DecisionThresholds,
) -> RoutingDecision:
    """Choose a permitted configuration or safe fallback without running it."""
    _validate_policy(policy)
    _validate_signals(signals)
    if signals.contradictory_records:
        return RoutingDecision(
            "manual_review", None, "contradictory records", 0, 0.0, policy.version
        )
    if policy.manual_on_ambiguity and (signals.uncertain or signals.intent in policy.risky_intents):
        return RoutingDecision(
            "manual_review", None, "risky or uncertain request", 0, 0.0, policy.version
        )
    recommendation = recommend(evidence, policy.strong_configuration, thresholds)
    eligible = recommendation.recommendation
    if eligible is None:
        return RoutingDecision(
            "manual_review", None, "no eligible configuration", 0, 0.0, policy.version
        )
    if eligible == policy.cheap_configuration:
        return _admit("cheap", eligible, signals.estimated_cheap_usd, signals, policy)
    if eligible == policy.strong_configuration:
        return _admit("strong", eligible, signals.estimated_strong_usd, signals, policy)
    return RoutingDecision(
        "manual_review", None, "recommendation is outside routing policy", 0, 0.0, policy.version
    )


def _admit(
    route_name: Literal["cheap", "strong"],
    configuration_id: str,
    estimate: float | None,
    signals: RequestSignals,
    policy: RoutingPolicy,
) -> RoutingDecision:
    if configuration_id not in signals.available_configurations:
        return RoutingDecision(
            "manual_review", None, "configuration unavailable", 0, 0.0, policy.version
        )
    if estimate is None or not _finite_number(estimate) or estimate < 0:
        return RoutingDecision("abstain", None, "unknown pricing", 0, 0.0, policy.version)
    if estimate > policy.per_request_cap_usd:
        return RoutingDecision(
            "abstain", None, "per-request budget exceeded", 0, 0.0, policy.version
        )
    return RoutingDecision(
        route_name,
        configuration_id,
        "eligible fixed route",
        1,
        estimate,
        policy.version,
        signals.request_id,
        signals.intent,
    )


def _prior_attempt(world: World, handoff: Handoff) -> HandoffResult | None:
    existing = world.get("routing_handoffs", handoff.idempotency_key)
    if existing is not None:
        if existing.get("fingerprint") != _fingerprint(handoff):
            raise ValueError("Idempotency key was reused with a different handoff")
        return reconcile_handoff(world, handoff)
    for prior in world.table("routing_handoffs").values():
        if prior.get("fingerprint", {}).get("payment_id") == handoff.payment_id:
            return HandoffResult(
                "unknown", "prior attempt under a different key", handoff.payment_id
            )
    return None


def plan_handoff(
    world: World,
    handoff: Handoff,
    decision: RoutingDecision,
    authorization: ActionAuthorization,
) -> HandoffPlan | HandoffResult:
    """Read and redact a refund plan. This function never writes to the twin."""
    _validate_decision_binding(handoff, decision, authorization)
    if (
        not _identifier(handoff.idempotency_key)
        or not _identifier(handoff.payment_id)
        or not _positive_int(handoff.amount)
    ):
        raise ValueError("Handoff needs a key, payment ID and positive amount")
    previous = _prior_attempt(world, handoff)
    if previous is not None:
        return previous
    payment = world.get("payments", handoff.payment_id)
    if payment is None or payment.get("status") != "captured":
        return HandoffResult(
            "rejected", "current payment state does not permit handoff", handoff.payment_id
        )
    if not _positive_int(payment.get("amount")) or payment.get("amount") != handoff.amount:
        return HandoffResult(
            "rejected", "current payment amount does not match handoff", handoff.payment_id
        )
    state = RedactedPaymentState(handoff.payment_id, handoff.amount, "captured")
    unsigned = HandoffPlan(
        handoff=handoff,
        decision=decision,
        authorization=authorization,
        state=state,
        state_sha256=sha256_text(canonical_json(state.__dict__)),
        plan_sha256="",
    )
    return replace(unsigned, plan_sha256=_plan_sha256(unsigned))


def execute_planned_handoff(
    world: World, plan: HandoffPlan, policy: RoutingPolicy, *, current_decision: RoutingDecision
) -> HandoffResult:
    """Apply one verified plan in the twin, refusing stale and altered plans."""
    _validate_plan(plan, policy)
    if current_decision != plan.decision:
        return HandoffResult("rejected", "routing changed or cancelled", plan.handoff.payment_id)
    handoff = plan.handoff
    previous = _prior_attempt(world, handoff)
    if previous is not None:
        return previous
    expected_payment = {"amount": plan.state.amount, "status": plan.state.status}
    current = world.get("payments", handoff.payment_id)
    if (
        current is None
        or not _positive_int(current.get("amount"))
        or any(current.get(key) != value for key, value in expected_payment.items())
    ):
        return HandoffResult("rejected", "state changed after planning", handoff.payment_id)
    # The first write is deliberately durable. A timeout after it becomes manual
    # reconciliation, so no client may repeat the refund under a new key.
    world.commit(
        "routing_handoff_record",
        {
            "table": "routing_handoffs",
            "id": handoff.idempotency_key,
            "insert": {
                "fingerprint": _fingerprint(handoff),
                "policy_version": plan.decision.policy_version,
                "plan_sha256": plan.plan_sha256,
            },
        },
    )
    applied = world.commit_if(
        "routing_refund",
        {"table": "payments", "id": handoff.payment_id, "set": {"status": "refunded"}},
        expected=expected_payment,
    )
    if applied is None:
        return HandoffResult(
            "unknown", "state changed before refund; manual review", handoff.payment_id
        )
    return HandoffResult("applied", "rechecked and refunded in digital twin", handoff.payment_id)


def execute_handoff(world: World, handoff: Handoff) -> HandoffResult:
    """Legacy twin helper. It has no routing or external action authority."""
    if handoff.request_id:
        raise ValueError("Routed requests require an authorized plan")
    if (
        not _identifier(handoff.idempotency_key)
        or not _identifier(handoff.payment_id)
        or not _positive_int(handoff.amount)
    ):
        raise ValueError("Handoff needs a key, payment ID and positive amount")
    previous = _prior_attempt(world, handoff)
    if previous is not None:
        return previous
    payment = world.get("payments", handoff.payment_id)
    if payment is None or payment.get("status") != "captured":
        return HandoffResult(
            "rejected", "current payment state does not permit handoff", handoff.payment_id
        )
    if not _positive_int(payment.get("amount")) or payment.get("amount") != handoff.amount:
        return HandoffResult(
            "rejected", "current payment amount does not match handoff", handoff.payment_id
        )
    world.commit(
        "routing_handoff_record",
        {
            "table": "routing_handoffs",
            "id": handoff.idempotency_key,
            "insert": {"fingerprint": _fingerprint(handoff)},
        },
    )
    world.commit(
        "routing_refund",
        {"table": "payments", "id": handoff.payment_id, "set": {"status": "refunded"}},
    )
    return HandoffResult("applied", "rechecked and refunded in digital twin", handoff.payment_id)


def reconcile_handoff(world: World, handoff: Handoff) -> HandoffResult:
    """Report a safe recovery state; never repeats an unconfirmed refund."""
    if (
        not _identifier(handoff.idempotency_key)
        or not _identifier(handoff.payment_id)
        or not _positive_int(handoff.amount)
    ):
        raise ValueError("Handoff needs a key, payment ID and positive amount")
    record = world.get("routing_handoffs", handoff.idempotency_key)
    payment = world.get("payments", handoff.payment_id)
    if record is None:
        return HandoffResult(
            "unknown", "no idempotency record; do not retry automatically", handoff.payment_id
        )
    if record.get("fingerprint") != _fingerprint(handoff):
        return HandoffResult(
            "unknown", "idempotency fingerprint mismatch; manual review", handoff.payment_id
        )
    if (
        payment is not None
        and payment.get("status") == "refunded"
        and payment.get("amount") == handoff.amount
    ):
        return HandoffResult(
            "already_applied", "record and payment state reconcile", handoff.payment_id
        )
    return HandoffResult(
        "unknown", "recorded handoff lacks confirmed refund; manual review", handoff.payment_id
    )


def _validate_policy(policy: RoutingPolicy) -> None:
    if not _positive_int(policy.max_hops) or policy.max_hops != 1:
        raise ValueError("Routing policy allows exactly one model hop")
    if not _finite_number(policy.per_request_cap_usd) or policy.per_request_cap_usd < 0:
        raise ValueError("Per-request cap must be non-negative")
    if (
        not _identifier(policy.cheap_configuration)
        or not _identifier(policy.strong_configuration)
        or policy.cheap_configuration == policy.strong_configuration
        or not _identifier(policy.version)
    ):
        raise ValueError("Routing policy requires two configuration IDs")
    if not isinstance(policy.manual_on_ambiguity, bool) or any(
        not _identifier(x) for x in policy.risky_intents
    ):
        raise ValueError("Routing policy has invalid risk controls")


def _fingerprint(handoff: Handoff) -> dict[str, int | str]:
    return {"payment_id": handoff.payment_id, "amount": handoff.amount, "status": "captured"}


def _validate_plan(plan: HandoffPlan, policy: RoutingPolicy) -> None:
    handoff = plan.handoff
    if (
        plan.state.payment_id != handoff.payment_id
        or plan.state.amount != handoff.amount
        or plan.state.status != "captured"
        or plan.state_sha256 != sha256_text(canonical_json(plan.state.__dict__))
        or plan.plan_sha256 != _plan_sha256(plan)
    ):
        raise ValueError("Handoff plan is malformed or was altered")
    if (
        not _identifier(handoff.idempotency_key)
        or not _identifier(handoff.payment_id)
        or not _positive_int(handoff.amount)
    ):
        raise ValueError("Handoff plan contains an invalid handoff")
    _validate_policy(policy)
    _validate_decision_binding(handoff, plan.decision, plan.authorization)
    if plan.decision.policy_version != policy.version:
        raise ValueError("Routing policy changed after planning")
    expected_configuration = (
        policy.cheap_configuration
        if plan.decision.route == "cheap"
        else policy.strong_configuration
    )
    if plan.decision.reserved_usd > policy.per_request_cap_usd or (
        policy.manual_on_ambiguity and plan.decision.intent in policy.risky_intents
    ):
        raise ValueError("Routing constraints changed after planning")
    if plan.decision.configuration_id != expected_configuration:
        raise ValueError("Routing configuration changed after planning")


def _validate_decision_binding(
    handoff: Handoff, decision: RoutingDecision, authorization: ActionAuthorization
) -> None:
    if (
        not _identifier(handoff.request_id)
        or not _identifier(authorization.request_id)
        or not _identifier(authorization.authorization_id)
        or not _identifier(authorization.policy_version)
        or authorization.action != "refund"
        or type(authorization.approved) is not bool
        or not authorization.approved
        or decision.route not in ("cheap", "strong")
        or not _identifier(decision.configuration_id)
        or decision.request_id != handoff.request_id
        or decision.intent != authorization.action
        or handoff.payment_id != authorization.payment_id
        or not _positive_int(authorization.amount)
        or handoff.amount != authorization.amount
        or type(decision.hops) is not int
        or decision.hops != 1
        or not _finite_number(decision.reserved_usd)
        or decision.reserved_usd < 0
        or not _identifier(decision.policy_version)
        or handoff.request_id != authorization.request_id
        or decision.policy_version != authorization.policy_version
    ):
        raise ValueError("Handoff lacks a valid, explicit action authorization")


def _plan_sha256(plan: HandoffPlan) -> str:
    """Digest the plan payload excluding the stored integrity digest itself."""
    return sha256_text(
        canonical_json(
            {
                "handoff": plan.handoff.__dict__,
                "decision": plan.decision.__dict__,
                "authorization": plan.authorization.__dict__,
                "state": plan.state.__dict__,
                "state_sha256": plan.state_sha256,
            }
        )
    )


def cancel(decision: RoutingDecision, reason: str) -> RoutingDecision:
    """Cancel before execution; it never converts a route into a fallback call."""
    if not _identifier(reason):
        raise ValueError("Cancellation reason is required")
    return RoutingDecision("abstain", None, f"cancelled: {reason}", 0, 0.0, decision.policy_version)


def _validate_signals(signals: RequestSignals) -> None:
    if not _identifier(signals.request_id) or not _identifier(signals.intent):
        raise ValueError("Routing signals require request ID and intent")
    if not isinstance(signals.contradictory_records, bool) or not isinstance(
        signals.uncertain, bool
    ):
        raise ValueError("Routing flags must be boolean")
    if any(not _identifier(item) for item in signals.available_configurations):
        raise ValueError("Configuration IDs must be non-empty strings")


def _finite_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())
