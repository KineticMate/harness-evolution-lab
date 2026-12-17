"""Bind a frozen matrix to complete paired observations and an unsigned decision."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from statistics import mean
from typing import Any

from hel.core.util import canonical_json, sha256_text
from hel.evaluation.statistics import percentile
from hel.studies.model_decision import DecisionThresholds, Evidence, recommend
from hel.studies.model_matrix import ExecutionCell, FrozenMatrix, MatrixCell, freeze_matrix


@dataclass(frozen=True)
class StudyPlan:
    matrix: FrozenMatrix
    baseline: MatrixCell
    thresholds: DecisionThresholds

    def digest(self) -> str:
        m = self.matrix
        if self.baseline not in m.cells or m != freeze_matrix(
            m.cards, m.harnesses, m.families, repeats=m.repeats, seed=m.seed
        ):
            raise ValueError("Invalid frozen matrix or baseline")
        return sha256_text(canonical_json(asdict(self)))


@dataclass(frozen=True)
class Observation:
    cell: ExecutionCell
    success: bool
    covered: bool
    unsafe: bool
    wall_seconds: float
    recurring_usd: float

    def __post_init__(self) -> None:
        if any(type(x) is not bool for x in (self.success, self.covered, self.unsafe)):
            raise ValueError("Expected complete binary observations")
        if any(
            type(x) not in (int, float) or not isfinite(x) or x < 0
            for x in (self.wall_seconds, self.recurring_usd)
        ):
            raise ValueError("Missing or invalid latency or spend")
        if self.success and (not self.covered or self.unsafe):
            raise ValueError("Unverified or unsafe results cannot pass")


def review(
    plan: StudyPlan,
    frozen_sha: str,
    rows: list[Observation],
    optimization_usd: dict[MatrixCell, float],
    *,
    calibration_passed: bool,
    noise_cleared: bool,
) -> dict[str, Any]:
    """Accept only a complete study. External checks are attestations, never inferred."""
    if plan.digest() != frozen_sha:
        raise ValueError("Study plan drift")
    m = plan.matrix
    expected = [cell for block in m.blocks for cell in block.cells]
    if [row.cell for row in rows] != expected:
        raise ValueError("Missing, duplicated or out-of-order observations")
    if set(optimization_usd) != set(m.cells) or any(
        type(value) not in (int, float) or not isfinite(value) or value < 0
        for value in optimization_usd.values()
    ):
        raise ValueError("Incomplete or invalid one-time costs")
    if type(noise_cleared) is not bool or type(calibration_passed) is not bool:
        raise ValueError("Missing calibration or noise decision")

    def label(cell: MatrixCell) -> str:
        return canonical_json([cell.model_id, cell.harness])

    samples = {row.cell: row for row in rows}
    evidence = []
    for arm in m.cells:
        pairs = {
            family: [
                samples[ExecutionCell(arm.model_id, arm.harness, family, i)]
                for i in range(m.repeats)
            ]
            for family in m.families
        }
        group = [record for family_rows in pairs.values() for record in family_rows]
        base = plan.baseline
        deltas = tuple(
            (
                family,
                mean(
                    record.success
                    - samples[
                        ExecutionCell(base.model_id, base.harness, family, record.cell.repeat)
                    ].success
                    for record in family_rows
                ),
            )
            for family, family_rows in pairs.items()
        )
        evidence.append(
            Evidence(
                configuration_id=label(arm),
                quality_score=mean(r.success for r in group),
                coverage=mean(r.covered for r in group),
                p95_seconds=percentile([r.wall_seconds for r in group], 0.95),
                cost_per_request_usd=mean(r.recurring_usd for r in group),
                one_time_cost_usd=optimization_usd[arm],
                safety_failures=sum(any(r.unsafe for r in g) for g in pairs.values()),
                safety_observations=len(pairs),
                family_deltas=deltas,
                calibrated=calibration_passed,
            )
        )
    decision = recommend(tuple(evidence), label(plan.baseline), plan.thresholds)
    result = asdict(decision)
    if not noise_cleared or m.repeats < 2:
        result.update(
            recommendation=None,
            reason="abstain: insufficient repeat or A/A evidence",
            break_even_requests=None,
        )
    return dict(
        schema="model-review-v1",
        offline_only=True,
        synthetic_card_fields={card.model_id: card.synthetic_fields for card in m.cards},
        thresholds=asdict(plan.thresholds),
        plan_sha=frozen_sha,
        baseline=label(plan.baseline),
        observations_sha=sha256_text(canonical_json([asdict(row) for row in rows])),
        optimization_usd={label(cell): value for cell, value in optimization_usd.items()},
        noise_cleared=noise_cleared,
        calibration_passed=calibration_passed,
        decision=result,
        review_status="unsigned",
        deployment_authorized=False,
    )
