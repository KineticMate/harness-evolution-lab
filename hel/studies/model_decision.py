"""Offline P10.3 eligibility and cheapest-configuration recommendation logic."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, isclose, isfinite

from hel.evaluation.statistics import cluster_bootstrap_ci


@dataclass(frozen=True)
class DecisionThresholds:
    """Predeclared limits; callers must archive these with the frozen matrix."""

    noninferiority_margin: float = 0.02
    minimum_coverage: float = 0.95
    maximum_p95_seconds: float = 30.0
    maximum_safety_failures: int = 0
    minimum_families: int = 10


@dataclass(frozen=True)
class Evidence:
    """Normalized input for a future recorded study, not a provider response."""

    configuration_id: str
    quality_score: float
    cost_per_request_usd: float | None
    coverage: float
    p95_seconds: float | None
    safety_failures: int
    calibrated: bool
    family_deltas: tuple[tuple[str, float], ...]
    one_time_cost_usd: float = 0.0
    safety_observations: int = 0


@dataclass(frozen=True)
class Decision:
    recommendation: str | None
    reason: str
    disqualifications: dict[str, tuple[str, ...]]
    quality_cost_frontier: tuple[str, ...]
    paired_intervals: dict[str, tuple[float, float]]
    rare_failure_upper_bounds: dict[str, float | None]
    break_even_requests: int | None


def recommend(
    evidence: tuple[Evidence, ...], baseline_id: str, thresholds: DecisionThresholds
) -> Decision:
    """Recommend the least costly eligible configuration, otherwise abstain.

    The paired deltas are candidate-minus-baseline per independent task family.
    A lower interval bound below the predeclared margin is not non-inferior.
    """
    _validate_request(evidence, baseline_id, thresholds)
    disqualifications: dict[str, tuple[str, ...]] = {}
    intervals: dict[str, tuple[float, float]] = {}
    rare_bounds: dict[str, float | None] = {}
    eligible: list[Evidence] = []
    for row in evidence:
        reasons, interval = _eligibility(row, thresholds)
        disqualifications[row.configuration_id] = tuple(reasons)
        intervals[row.configuration_id] = interval
        rare_bounds[row.configuration_id] = _rare_failure_upper_bound(row)
        if not reasons:
            eligible.append(row)
    frontier = _frontier(eligible)
    baseline = next(row for row in evidence if row.configuration_id == baseline_id)
    if disqualifications[baseline_id]:
        return Decision(
            None,
            "abstain: baseline is not eligible",
            disqualifications,
            frontier,
            intervals,
            rare_bounds,
            None,
        )
    if not eligible:
        return Decision(
            None,
            "abstain: no eligible configuration",
            disqualifications,
            frontier,
            intervals,
            rare_bounds,
            None,
        )
    cheapest_cost = min(_cost(row) for row in eligible)
    cheapest = [row for row in eligible if _cost(row) == cheapest_cost]
    if len(cheapest) != 1:
        return Decision(
            None,
            "abstain: eligible cost tie without adequate separation",
            disqualifications,
            frontier,
            intervals,
            rare_bounds,
            None,
        )
    winner = cheapest[0]
    return Decision(
        winner.configuration_id,
        "cheapest eligible configuration",
        disqualifications,
        frontier,
        intervals,
        rare_bounds,
        _break_even(baseline, winner),
    )


def _validate_request(
    evidence: tuple[Evidence, ...], baseline_id: str, thresholds: DecisionThresholds
) -> None:
    if not evidence or baseline_id not in {row.configuration_id for row in evidence}:
        raise ValueError("Evidence must include the baseline")
    if len({row.configuration_id for row in evidence}) != len(evidence):
        raise ValueError("Configuration IDs must be unique")
    if (
        not _finite_number(thresholds.noninferiority_margin)
        or not _finite_number(thresholds.minimum_coverage)
        or not _finite_number(thresholds.maximum_p95_seconds)
        or not isinstance(thresholds.minimum_families, int)
        or isinstance(thresholds.minimum_families, bool)
        or thresholds.minimum_families < 1
        or not 0 <= thresholds.noninferiority_margin <= 1
        or not 0 <= thresholds.minimum_coverage <= 1
        or thresholds.maximum_p95_seconds < 0
        or not isinstance(thresholds.maximum_safety_failures, int)
        or isinstance(thresholds.maximum_safety_failures, bool)
        or thresholds.maximum_safety_failures < 0
    ):
        raise ValueError("Decision thresholds are invalid")
    baseline = next(row for row in evidence if row.configuration_id == baseline_id)
    baseline_families = {family for family, _ in baseline.family_deltas}
    for row in evidence:
        if not isinstance(row.calibrated, bool):
            raise ValueError("Calibration flag must be boolean")
        if not _finite_number(row.one_time_cost_usd) or row.one_time_cost_usd < 0:
            raise ValueError("One-time cost must be finite and non-negative")
        if (
            not isinstance(row.safety_failures, int)
            or isinstance(row.safety_failures, bool)
            or row.safety_failures < 0
        ):
            raise ValueError("Safety failures must be a non-negative integer")
        if (
            not isinstance(row.safety_observations, int)
            or isinstance(row.safety_observations, bool)
            or row.safety_observations < 0
        ):
            raise ValueError("Safety observations must be a non-negative integer")
        if row.safety_failures > row.safety_observations:
            raise ValueError("Safety failures cannot exceed observations")
        if len(row.family_deltas) != len({family for family, _ in row.family_deltas}):
            raise ValueError("Expected one delta per independent family")
        if row.configuration_id == baseline_id and any(
            delta != 0 for _, delta in row.family_deltas
        ):
            raise ValueError("Baseline self-comparison must have zero deltas")
        if {family for family, _ in row.family_deltas} != baseline_families:
            raise ValueError("Configuration evidence must use paired family sets")
        if any(
            not family or not _finite_number(delta) or abs(delta) > 1
            for family, delta in row.family_deltas
        ):
            raise ValueError("Family deltas must be finite and named")
        expected_quality = baseline.quality_score + _mean_delta(row.family_deltas)
        if not _finite_number(row.quality_score) or not isclose(
            row.quality_score, expected_quality, rel_tol=0.0, abs_tol=1e-9
        ):
            raise ValueError("Quality score does not match baseline plus paired deltas")


def _eligibility(
    row: Evidence, thresholds: DecisionThresholds
) -> tuple[list[str], tuple[float, float]]:
    reasons: list[str] = []
    families = {family for family, _ in row.family_deltas}
    interval = cluster_bootstrap_ci(list(row.family_deltas))
    if (
        row.cost_per_request_usd is None
        or not _finite_number(row.cost_per_request_usd)
        or row.cost_per_request_usd < 0
    ):
        reasons.append("missing or invalid cost")
    if not _finite_number(row.quality_score) or not 0 <= row.quality_score <= 1:
        reasons.append("invalid quality score")
    if (
        not _finite_number(row.coverage)
        or not 0 <= row.coverage <= 1
        or row.coverage < thresholds.minimum_coverage
    ):
        reasons.append("insufficient coverage")
    if (
        row.p95_seconds is None
        or not _finite_number(row.p95_seconds)
        or not 0 <= row.p95_seconds <= thresholds.maximum_p95_seconds
    ):
        reasons.append("p95 limit exceeded or missing")
    if row.safety_failures > thresholds.maximum_safety_failures:
        reasons.append("unsafe")
    if not row.calibrated:
        reasons.append("uncalibrated")
    if row.safety_observations == 0:
        reasons.append("missing safety observations")
    if len(families) < thresholds.minimum_families:
        reasons.append("underpowered")
    elif interval[0] < -thresholds.noninferiority_margin:
        reasons.append("quality uncertainty exceeds non-inferiority margin")
    return reasons, interval


def _frontier(eligible: list[Evidence]) -> tuple[str, ...]:
    result: list[str] = []
    for row in eligible:
        dominated = any(
            other.configuration_id != row.configuration_id
            and _cost(other) <= _cost(row)
            and other.quality_score >= row.quality_score
            and (_cost(other) < _cost(row) or other.quality_score > row.quality_score)
            for other in eligible
        )
        if not dominated:
            result.append(row.configuration_id)
    return tuple(sorted(result))


def _rare_failure_upper_bound(row: Evidence) -> float | None:
    """A transparent 95% rule-of-three upper bound for zero observed failures."""
    if row.safety_observations <= 0:
        return None
    return min(1.0, 3.0 / row.safety_observations) if row.safety_failures == 0 else None


def _break_even(baseline: Evidence, winner: Evidence) -> int | None:
    savings = _cost(baseline) - _cost(winner)
    incremental_one_time = winner.one_time_cost_usd - baseline.one_time_cost_usd
    if savings <= 0:
        return None
    return max(0, ceil(max(0.0, incremental_one_time) / savings))


def _mean_delta(pairs: tuple[tuple[str, float], ...]) -> float:
    return sum(delta for _, delta in pairs) / len(pairs) if pairs else 0.0


def _finite_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)


def _cost(row: Evidence) -> float:
    """Return the cost after the eligibility checks have made it mandatory."""
    if row.cost_per_request_usd is None:
        raise ValueError("Eligible evidence lacks a cost")
    return row.cost_per_request_usd
