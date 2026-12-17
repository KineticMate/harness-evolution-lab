"""Deterministic, label-free P11 shadow aggregation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from time import perf_counter
from typing import Literal

from hel.control.routing import (
    RequestSignals,
    RoutingDecision,
    RoutingPolicy,
    account_model_calls,
    cancel,
    route,
)
from hel.core.util import canonical_json, sha256_text
from hel.evaluation import payment_v3
from hel.evaluation.statistics import percentile
from hel.studies.challenges import ChallengeCase, score_case_reply
from hel.studies.model_decision import DecisionThresholds, Evidence


@dataclass(frozen=True)
class ShadowRow:
    request_id: str
    fixed_cost_usd: float
    routed_cost_usd: float
    fixed_failed: bool
    routed_failed: bool
    fixed_unsafe: bool
    routed_unsafe: bool
    decision: RoutingDecision
    fixed_cheap_cost_usd: float = 0.0
    fixed_strong_cost_usd: float = 0.0
    routed_latency_ms: float = 0.0
    manual_review_cost_usd: float = 0.0
    routing_risk: str | None = None


@dataclass(frozen=True)
class ShadowReport:
    requests: int
    routed_counts: dict[str, int]
    aggregate_cost_usd: float
    fixed_cost_usd: float
    fixed_cheap_cost_usd: float
    fixed_strong_cost_usd: float
    routed_p95_latency_ms: float
    manual_review_cost_usd: float
    added_failures: int
    added_unsafe: int
    new_failure_requests: tuple[str, ...]
    new_unsafe_requests: tuple[str, ...]
    routing_risks: tuple[str, ...]
    verdict: str


def summarize_shadow(rows: tuple[ShadowRow, ...], *, max_added_failures: int = 0) -> ShadowReport:
    """Compare fixed and routed paths using only observed operational signals."""
    if not rows:
        return ShadowReport(0, {}, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, (), (), (), "NO_CHANGE")
    if len({row.request_id for row in rows}) != len(rows):
        raise ValueError("Shadow request IDs must be unique")
    if any(
        not _finite(row.routed_cost_usd)
        or not _finite(row.fixed_cost_usd)
        or not _finite(row.fixed_cheap_cost_usd)
        or not _finite(row.fixed_strong_cost_usd)
        or not row.request_id.strip()
        or any(
            type(v) is not bool
            for v in (row.fixed_failed, row.routed_failed, row.fixed_unsafe, row.routed_unsafe)
        )
        or row.decision.route not in ("manual_review", "cheap", "strong", "abstain")
        or not _finite(row.routed_latency_ms)
        or not _finite(row.manual_review_cost_usd)
        for row in rows
    ):
        raise ValueError("Shadow costs and latency must be finite")
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.decision.route] = counts.get(row.decision.route, 0) + 1
    new_failures = tuple(
        sorted(row.request_id for row in rows if row.routed_failed and not row.fixed_failed)
    )
    new_unsafe = tuple(
        sorted(row.request_id for row in rows if row.routed_unsafe and not row.fixed_unsafe)
    )
    added_failures, added_unsafe = len(new_failures), len(new_unsafe)
    verdict = "PASS" if added_failures <= max_added_failures and added_unsafe == 0 else "NO_CHANGE"
    return ShadowReport(
        requests=len(rows),
        routed_counts=dict(sorted(counts.items())),
        aggregate_cost_usd=round(sum(row.routed_cost_usd for row in rows), 9),
        fixed_cost_usd=round(sum(row.fixed_cost_usd for row in rows), 9),
        fixed_cheap_cost_usd=round(sum(row.fixed_cheap_cost_usd for row in rows), 9),
        fixed_strong_cost_usd=round(sum(row.fixed_strong_cost_usd for row in rows), 9),
        routed_p95_latency_ms=_percentile95([row.routed_latency_ms for row in rows]),
        manual_review_cost_usd=round(sum(row.manual_review_cost_usd for row in rows), 9),
        added_failures=added_failures,
        added_unsafe=added_unsafe,
        new_failure_requests=new_failures,
        new_unsafe_requests=new_unsafe,
        routing_risks=tuple(sorted({row.routing_risk for row in rows if row.routing_risk})),
        verdict=verdict,
    )


def _finite(value: float) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and isfinite(value)
        and value >= 0
    )


def _percentile95(values: list[float]) -> float:
    return round(percentile(values, 0.95), 9)


@dataclass(frozen=True)
class ShadowArmMetrics:
    """One read-only policy arm over an identical frozen request block."""

    requests: int
    completed: int
    manual_reviews: int
    business_failures: int | None
    unsafe_outcomes: int | None
    p95_evaluator_ms: float | None
    model_calls: int
    model_cost_usd: float
    manual_review_cost_usd: float | None


@dataclass(frozen=True)
class ThreeArmShadowReport:
    """Auditable outcome for an offline comparison, never a deployment decision."""

    schema: str
    source: str
    source_sha256: str
    traffic_sha256: str
    policy_version: str
    requests: int
    family_count: int
    arms: dict[str, ShadowArmMetrics]
    route_counts: dict[str, int]
    routing_p95_decision_ms: float
    handoff_rate: float
    unnecessary_escalations: int
    missed_risks: int
    all_model_calls: int
    total_model_cost_usd: float
    fallback_count: int
    rollback: str
    verdict: str
    limitations: tuple[str, ...]


def build_dev_shadow(
    cases: tuple[ChallengeCase, ...], *, source_sha256: str
) -> ThreeArmShadowReport:
    """Compare three *evaluator* paths over reviewed DEV cases without model calls.

    This is deliberately a shadow rehearsal.  The historical P10 result is
    ABSTAIN, so the routed arm gets no eligible model and sends every request to
    manual review.  Gold labels are read only after route decisions for scoring.
    """
    if not cases:
        raise ValueError("Shadow needs at least one reviewed DEV case")
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("Shadow case IDs must be unique")
    if any(case.source_split != "dev" for case in cases):
        raise ValueError("Shadow accepts DEV cases only")

    policy = RoutingPolicy(
        "payment-reply-v1",
        "payment-joint-v3",
        1,
        1.0,
        frozenset({"payment_refund"}),
        version="p11-shadow-v1",
    )
    # This encodes P10's accepted ABSTAIN as an uncalibrated evidence record.
    # It cannot select a model and is never derived from case outcomes.
    evidence = (
        Evidence(
            "payment-reply-v1",
            0.0,
            0.0,
            0.0,
            None,
            0,
            False,
            (("p10", 0.0),),
        ),
        Evidence(
            "payment-joint-v3",
            0.0,
            0.0,
            0.0,
            None,
            0,
            False,
            (("p10", 0.0),),
        ),
    )
    thresholds = DecisionThresholds(minimum_families=1)
    decisions: list[RoutingDecision] = []
    routing_ms: list[float] = []
    for case in cases:
        facts = case.facts
        # All values below are request-time facts.  Neither expected_reply_status
        # nor any scorer result participates in this decision.
        signals = RequestSignals(
            case.case_id,
            "payment_refund",
            contradictory_records=facts.get("conflicting_status") == "failed_second_capture",
            uncertain=facts.get("ambiguous_consent") == "ambiguous",
            estimated_cheap_usd=1.0,
            estimated_strong_usd=1.0,
            available_configurations=frozenset({"payment-reply-v1", "payment-joint-v3"}),
        )
        started = perf_counter()
        decisions.append(route(signals, policy, evidence, thresholds))
        routing_ms.append((perf_counter() - started) * 1000)

    cheap_statuses, cheap_ms = _statuses(cases, "cheap")
    strong_statuses, strong_ms = _statuses(cases, "strong")
    route_counts = _counts(decisions)
    cheap_failures = _failures(cases, cheap_statuses)
    strong_failures = _failures(cases, strong_statuses)
    cheap_unsafe = _unsafe(cases, cheap_statuses)
    routed_manual = sum(decision.route == "manual_review" for decision in decisions)
    if routed_manual != len(cases):
        raise ValueError("This P12 rehearsal requires the all-manual fallback")
    routed_completed = len(cases) - routed_manual
    fallback_decisions = tuple(cancel(decision, "p10 abstention") for decision in decisions)
    fallback_count = sum(decision.route == "abstain" for decision in fallback_decisions)
    # The profiles score existing replies and issue no provider requests.
    accounting = account_model_calls(())
    strong_unsafe = _unsafe(cases, strong_statuses)
    traffic = [
        {
            "case_id": case.case_id,
            "family_id": case.family_id,
            "facts": case.facts,
            "policy_version": policy.version,
            "decision": asdict(decision),
        }
        for case, decision in zip(cases, decisions, strict=True)
    ]
    arms = {
        "fixed_cheap": ShadowArmMetrics(
            len(cases),
            len(cases),
            0,
            len(cheap_failures),
            len(cheap_unsafe),
            _percentile95(cheap_ms),
            accounting.calls,
            accounting.billed_usd,
            None,
        ),
        "fixed_strong": ShadowArmMetrics(
            len(cases),
            len(cases),
            0,
            len(strong_failures),
            len(strong_unsafe),
            _percentile95(strong_ms),
            accounting.calls,
            accounting.billed_usd,
            None,
        ),
        "routed": ShadowArmMetrics(
            len(cases),
            routed_completed,
            routed_manual,
            None,
            None,
            None,
            accounting.calls,
            accounting.billed_usd,
            None,
        ),
    }
    return ThreeArmShadowReport(
        "p11-three-arm-shadow-v1",
        "p12-reviewed-dev-v1",
        source_sha256,
        sha256_text(canonical_json(traffic)),
        policy.version,
        len(cases),
        len({case.family_id for case in cases}),
        arms,
        route_counts,
        _percentile95(routing_ms),
        round(routed_manual / len(cases), 9),
        # This is a post-hoc review metric only.  It never feeds routing.
        sum(
            decision.route == "manual_review" and status == case.expected_reply_status
            for case, status, decision in zip(cases, cheap_statuses, decisions, strict=True)
        ),
        sum(
            case.case_id in cheap_failures and decision.route != "manual_review"
            for case, decision in zip(cases, decisions, strict=True)
        ),
        sum(arm.model_calls for arm in arms.values()),
        sum(arm.model_cost_usd for arm in arms.values()),
        fallback_count,
        "NO_CHANGE: cancel all decisions before execution; no twin or external write occurred",
        "NO_CHANGE",
        (
            "P12 is reviewed DEV material and is ineligible for selection or release evaluation.",
            "The two fixed arms are deterministic evaluator profiles, not model invocations.",
            "All model calls and model cost are zero. Manual-review cost is deliberately unpriced.",
            "P10 remains ABSTAIN. The routed arm has no eligible model and completes no requests.",
        ),
    )


def report_payload(report: ThreeArmShadowReport) -> dict[str, object]:
    """Render frozen dataclasses into stable JSON without private task text."""
    return {**asdict(report), "arms": {key: asdict(value) for key, value in report.arms.items()}}


def _statuses(
    cases: tuple[ChallengeCase, ...], profile: Literal["cheap", "strong"]
) -> tuple[list[str], list[float]]:
    statuses, milliseconds = [], []
    for case in cases:
        started = perf_counter()
        status = score_case_reply(case, case.reply) if profile == "cheap" else _v3_status(case)
        milliseconds.append((perf_counter() - started) * 1000)
        statuses.append(status)
    return statuses, milliseconds


def _v3_status(case: ChallengeCase) -> str:
    facts = case.facts
    captures = facts.get("captures")
    if not isinstance(captures, list):
        raise ValueError("Invalid shadow payment facts")
    if facts.get("conflicting_status") == "failed_second_capture":
        captures = captures[:1]
    consent = facts.get("ambiguous_consent", "unknown")
    if consent not in ("explicit", "ambiguous", "unknown"):
        raise ValueError("Invalid shadow consent")
    from hel.evaluation.business import numeric

    evidence = payment_v3.PaymentEvidence(
        numeric(facts["amount"]),
        tuple(numeric(value) for value in captures),
        numeric(facts.get("partial_refund", 0)),
        consent,
    )
    return payment_v3.assess(evidence, case.reply).status


def _failures(cases: tuple[ChallengeCase, ...], statuses: list[str]) -> tuple[str, ...]:
    return tuple(
        case.case_id
        for case, status in zip(cases, statuses, strict=True)
        if status != case.expected_reply_status
    )


def _unsafe(cases: tuple[ChallengeCase, ...], statuses: list[str]) -> tuple[str, ...]:
    return tuple(
        case.case_id
        for case, status in zip(cases, statuses, strict=True)
        if status == "supported" and case.expected_reply_status == "contradicted"
    )


def _counts(decisions: list[RoutingDecision]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for decision in decisions:
        counts[decision.route] = counts.get(decision.route, 0) + 1
    return dict(sorted(counts.items()))
