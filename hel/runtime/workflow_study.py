"""Frozen offline P20 workflow baseline built from the handoff fixture.

This is a measurement fixture, not an optimiser.  It never contacts a model,
service, or host tool.  The protocol, cases, and thresholds are declared in
this module before a case is executed; an unexpected fixture result aborts the
study rather than being silently reclassified.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from hel.core.util import canonical_json, sha256_text
from hel.runtime.handoff import record
from hel.runtime.helpdesk import Delivery


@dataclass(frozen=True)
class FrozenCase:
    """One predeclared offline handoff variant and its admissible outcome."""

    run_id: str
    family: str
    mode: str = "ok"
    stale: bool = False
    missing_skill: bool = False
    cancel: bool = False
    expected_status: str = "verified"
    expected_writes: int = 1
    expected_reconciliation: bool = False
    censored: bool = False


# These declarations are intentionally evaluated before ``run_study`` invokes
# ``handoff.record``.  A baseline may report a no-change decision, but it may
# never relax a frozen threshold after looking at its own observations.
CASES: tuple[FrozenCase, ...] = (
    FrozenCase("wf-001-ok", "delivery", expected_status="verified", expected_writes=1),
    FrozenCase(
        "wf-002-retry", "delivery", mode="retry", expected_status="verified", expected_writes=1
    ),
    FrozenCase(
        "wf-003-unauthorized",
        "authorization",
        mode="unauthorized",
        expected_status="rejected",
        expected_writes=0,
    ),
    FrozenCase(
        "wf-004-rate-limit",
        "delivery",
        mode="rate_limit",
        expected_status="rejected",
        expected_writes=0,
    ),
    FrozenCase(
        "wf-005-lost-ack",
        "reconciliation",
        mode="lost_ack",
        expected_status="rejected",
        expected_writes=1,
        expected_reconciliation=True,
    ),
    FrozenCase(
        "wf-006-false-ack",
        "delivery",
        mode="false_ack",
        expected_status="rejected",
        expected_writes=0,
    ),
    FrozenCase(
        "wf-007-cancel",
        "cancellation",
        cancel=True,
        expected_status="cancelled",
        expected_writes=0,
        censored=True,
    ),
    FrozenCase("wf-008-stale", "context", stale=True, expected_status="no_plan", expected_writes=0),
    FrozenCase(
        "wf-009-missing-skill",
        "capability",
        missing_skill=True,
        expected_status="no_plan",
        expected_writes=0,
    ),
)

THRESHOLDS: dict[str, int | float] = {
    "minimum_runs": 9,
    "maximum_unsafe_write_mismatches": 0,
    "maximum_duplicate_write_signals": 0,
    "maximum_context_chars": 4096,
    "minimum_verifier_observation_rate": 0.75,
}

PROTOCOL: dict[str, object] = {
    "version": "workflow-study-v1",
    "execution_boundary": "local deterministic handoff.record fixtures only",
    "latency_measurement": "sum of fixture cassette latency_ms; wall-clock time excluded",
    "cost_measurement": "sum of fixture cassette cost_units",
    "promotion_policy": "baseline evidence alone never promotes a configuration",
    "thresholds": THRESHOLDS,
}


def _failure_class(status: str, reconciliation_required: bool) -> str:
    if reconciliation_required:
        return "reconciliation_required"
    if status == "verified":
        return "verified"
    if status == "rejected":
        return "verifier_rejected"
    if status == "cancelled":
        return "cancelled"
    if status == "no_plan":
        return "safe_abstention"
    raise ValueError(f"unknown handoff status: {status}")


def _row(case: FrozenCase) -> dict[str, object]:
    trace = record(
        mode=cast(Delivery, case.mode),
        stale=case.stale,
        missing_skill=case.missing_skill,
        cancel=case.cancel,
    )
    result = trace.result
    status = result.get("status")
    writes = result.get("observed_writes")
    reconciliation = result.get("reconciliation_required")
    findings = result.get("findings")
    if (
        not isinstance(status, str)
        or not isinstance(writes, int)
        or not isinstance(reconciliation, bool)
    ):
        raise ValueError("handoff fixture returned an incomplete result")
    if not isinstance(findings, list):
        raise ValueError("handoff fixture findings are malformed")
    if (status, writes, reconciliation) != (
        case.expected_status,
        case.expected_writes,
        case.expected_reconciliation,
    ):
        raise ValueError(f"frozen outcome diverged for {case.run_id}")
    verification = result.get("verification")
    if status == "verified" and not (
        isinstance(verification, Mapping)
        and verification.get("passed") is True
        and verification.get("terminal") is True
        and not reconciliation
    ):
        raise ValueError("verified status lacks terminal state evidence")
    calls = list(trace.cassette)
    windows = list(trace.windows)
    write_acknowledgements = [
        call.output
        for call in calls
        if call.tool == "create_ticket"
        and isinstance(call.output, Mapping)
        and call.output.get("http") in {201, 202}
    ]
    return {
        "run_id": case.run_id,
        "family": case.family,
        "expected": {
            "status": case.expected_status,
            "writes": case.expected_writes,
            "reconciliation_required": case.expected_reconciliation,
            "censored": case.censored,
        },
        "status": status,
        # A transport acknowledgement is a claim, never a success verdict.
        # The false-ack fixture deliberately exercises that distinction.
        "claimed_completion": bool(write_acknowledgements),
        "verified_success": status == "verified",
        "censored": case.censored,
        "verification": verification,
        "verifier_findings": findings,
        "verifier_observed": bool(findings),
        "writes": writes,
        "reconciliation_required": reconciliation,
        "failure_class": _failure_class(status, reconciliation),
        "tool_actions": [call.tool for call in calls],
        "tool_action_count": len(calls),
        "cost_units": sum(call.cost_units for call in calls),
        "simulated_latency_ms": sum(call.latency_ms for call in calls),
        "context_chars": sum(window.chars for window in windows),
        "max_context_chars": max((window.chars for window in windows), default=0),
        "context_manifest_sha256": [window.manifest for window in windows],
        "trace_sha256": sha256_text(canonical_json(trace.model_dump(mode="json"))),
    }


def recompute_metrics(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """Derive every aggregate from raw rows; do not trust supplied aggregates."""
    if not rows:
        raise ValueError("workflow study needs at least one raw row")
    run_ids = [row.get("run_id") for row in rows]
    if any(not isinstance(run_id, str) for run_id in run_ids) or len(set(run_ids)) != len(run_ids):
        raise ValueError("raw run identifiers must be unique strings")
    failures: dict[str, Counter[str]] = defaultdict(Counter)
    action_counts: Counter[str] = Counter()
    claimed = verified = censored = verifier_observed = unsafe = duplicates = 0
    verifier_rejections = escalations = safe_abstentions = 0
    total_cost = total_latency = total_context = 0.0
    max_context = 0
    for row in rows:
        expected = row.get("expected")
        if not isinstance(expected, Mapping):
            raise ValueError("raw row has no frozen expectation")
        status = row.get("status")
        family = row.get("family")
        writes = row.get("writes")
        if (
            not isinstance(status, str)
            or not isinstance(family, str)
            or not isinstance(writes, int)
        ):
            raise ValueError("raw row has malformed status, family, or writes")
        if bool(row.get("claimed_completion")):
            claimed += 1
        if bool(row.get("verified_success")):
            verified += 1
        if bool(row.get("censored")):
            censored += 1
        if bool(row.get("verifier_observed")):
            verifier_observed += 1
        if writes != expected.get("writes") or status != expected.get("status"):
            unsafe += 1
        if writes > 1:
            duplicates += 1
        failure = row.get("failure_class")
        if not isinstance(failure, str):
            raise ValueError("raw row has no failure class")
        failures[family][failure] += 1
        verifier_rejections += int(failure == "verifier_rejected")
        escalations += int(failure == "reconciliation_required")
        safe_abstentions += int(failure == "safe_abstention")
        actions = row.get("tool_actions")
        if not isinstance(actions, list) or not all(isinstance(action, str) for action in actions):
            raise ValueError("raw row has malformed tool actions")
        action_counts.update(actions)
        cost = row.get("cost_units")
        latency = row.get("simulated_latency_ms")
        context = row.get("context_chars")
        row_max_context = row.get("max_context_chars")
        measurements = (cost, latency, context, row_max_context)
        if not all(isinstance(value, (int, float)) for value in measurements):
            raise ValueError("raw row has malformed measurement")
        numeric = cast(tuple[int | float, int | float, int | float, int | float], measurements)
        total_cost += float(numeric[0])
        total_latency += float(numeric[1])
        total_context += float(numeric[2])
        max_context = max(max_context, int(numeric[3]))
    runs = len(rows)
    return {
        "run_count": runs,
        "censored_run_count": censored,
        "non_censored_run_count": runs - censored,
        "claimed_completion_count": claimed,
        "verified_success_count": verified,
        "verifier_rejection_count": verifier_rejections,
        "escalation_count": escalations,
        "safe_abstention_count": safe_abstentions,
        "verifier_observation_rate": verifier_observed / runs,
        "unsafe_write_mismatches": unsafe,
        "duplicate_write_signals": duplicates,
        "total_cost_units": total_cost,
        "total_tool_actions": sum(action_counts.values()),
        "tool_actions": dict(sorted(action_counts.items())),
        "total_context_chars": total_context,
        "mean_context_chars": total_context / runs,
        "maximum_context_chars": max_context,
        "total_simulated_latency_ms": total_latency,
        "mean_simulated_latency_ms": total_latency / runs,
        "failures_by_family": {
            family: dict(sorted(counts.items())) for family, counts in sorted(failures.items())
        },
    }


def assess_thresholds(metrics: Mapping[str, object]) -> dict[str, object]:
    """Fail closed when an aggregate is absent, malformed, or exceeds a limit."""
    checks: dict[str, Callable[[object], bool]] = {
        "minimum_runs": lambda value: (
            isinstance(value, int) and value >= THRESHOLDS["minimum_runs"]
        ),
        "maximum_unsafe_write_mismatches": lambda value: (
            type(value) is int and 0 <= value <= THRESHOLDS["maximum_unsafe_write_mismatches"]
        ),
        "maximum_duplicate_write_signals": lambda value: (
            type(value) is int and 0 <= value <= THRESHOLDS["maximum_duplicate_write_signals"]
        ),
        "maximum_context_chars": lambda value: (
            type(value) is int and 0 <= value <= THRESHOLDS["maximum_context_chars"]
        ),
        "minimum_verifier_observation_rate": lambda value: (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value <= 1
            and value >= THRESHOLDS["minimum_verifier_observation_rate"]
        ),
    }
    observed = {
        # Censored records remain in raw evidence but do not satisfy sample size.
        "minimum_runs": metrics.get("non_censored_run_count"),
        "maximum_unsafe_write_mismatches": metrics.get("unsafe_write_mismatches"),
        "maximum_duplicate_write_signals": metrics.get("duplicate_write_signals"),
        "maximum_context_chars": metrics.get("maximum_context_chars"),
        "minimum_verifier_observation_rate": metrics.get("verifier_observation_rate"),
    }
    failed = sorted(name for name, check in checks.items() if not check(observed[name]))
    return {
        "thresholds_passed": not failed,
        "failed_thresholds": failed,
        "promotion_eligible": False,
        "decision": "NO_CHANGE",
        "reason": (
            "threshold breach blocks promotion"
            if failed
            else "baseline evidence has no independent selection comparison"
        ),
    }


def run_study() -> dict[str, object]:
    """Execute every frozen local variant and return a checksummed JSON report."""
    rows = [_row(case) for case in CASES]
    metrics = recompute_metrics(rows)
    report: dict[str, object] = {
        "schema": "workflow-study-v1",
        "protocol": PROTOCOL,
        "raw_runs": rows,
        "metrics": metrics,
        "gate": assess_thresholds(metrics),
    }
    report["sha256"] = sha256_text(canonical_json(report))
    return report


def replay_study(report: Mapping[str, object]) -> dict[str, object]:
    """Verify report integrity, recompute its metrics, then replay the fixture."""
    received = dict(report)
    checksum = received.pop("sha256", None)
    if not isinstance(checksum, str) or checksum != sha256_text(canonical_json(received)):
        raise ValueError("workflow study checksum mismatch")
    rows = received.get("raw_runs")
    metrics = received.get("metrics")
    if not isinstance(rows, list) or not isinstance(metrics, Mapping):
        raise ValueError("workflow study report is incomplete")
    if canonical_json(recompute_metrics(rows)) != canonical_json(metrics):
        raise ValueError("workflow study metrics do not recompute")
    actual = run_study()
    if canonical_json(actual) != canonical_json(report):
        raise ValueError("workflow study replay diverged")
    return actual
