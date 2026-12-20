"""Selection gate: constraints first, then evidence of improvement, else NO_CHANGE."""

from __future__ import annotations

from hel.control.policy import SelectionGate
from hel.core.types import CandidateVerdict, PairedReport, SelectionDecision
from hel.evaluation.compare import MIN_FAMILIES_FOR_CI
from hel.evolution.objectives import (
    describe_gain,
    objective_constraints,
    objective_gaps,
    objective_score,
)

_DEFAULT_GATE = SelectionGate()


def constraint_violations(report: PairedReport, gate: SelectionGate) -> list[str]:
    """Hard constraints. Any violation rejects the candidate regardless of quality."""
    reasons = objective_constraints(report, gate)
    if report.hard_failures > gate.max_hard_failures:
        reasons.append(f"{report.hard_failures} runs ended in error or over budget")
    if len(report.critical_regressions) > gate.max_critical_regressions:
        reasons.append(f"{len(report.critical_regressions)} critical tasks regressed")
    if report.cost_multiplier > gate.max_cost_multiplier:
        reasons.append(
            f"cost {report.cost_multiplier:.2f}x exceeds cap {gate.max_cost_multiplier:.2f}x"
        )
    if report.p95_latency_multiplier > gate.max_p95_latency_multiplier:
        reasons.append(
            f"p95 latency {report.p95_latency_multiplier:.2f}x exceeds cap "
            f"{gate.max_p95_latency_multiplier:.2f}x"
        )
    for name, category in report.per_category.items():
        if category.delta_pp < -gate.max_category_regression_pp:
            reasons.append(f"category {name} regressed by {category.delta_pp:.1f} pp")
    return reasons


def evidence_gaps(report: PairedReport, gate: SelectionGate) -> list[str]:
    """Is the measured improvement large and certain enough to act on?"""
    if gate.objective != "quality":
        return objective_gaps(report, gate)
    reasons: list[str] = []
    # A cluster bootstrap with one (or a few) families can be numerically
    # positive even though it has not sampled independent situations.  The
    # report already marks that interval as a smoke signal; selection must not
    # promote it as confirmatory quality evidence.
    if gate.require_ci_lower_bound_above_zero and report.n_families < MIN_FAMILIES_FOR_CI:
        reasons.append(f"needs at least {MIN_FAMILIES_FOR_CI} task families for quality inference")
    if report.delta_pp < gate.min_improvement_pp:
        reasons.append(
            f"improvement {report.delta_pp:+.2f} pp is below the minimum "
            f"{gate.min_improvement_pp:.2f} pp"
        )
    elif gate.require_ci_lower_bound_above_zero and report.ci95_pp[0] <= 0:
        reasons.append(
            f"needs more evidence: 95% CI [{report.ci95_pp[0]:+.2f}, {report.ci95_pp[1]:+.2f}] pp "
            "includes zero"
        )
    return reasons


def paired_decision(report: PairedReport, gate: SelectionGate) -> tuple[str, list[str]]:
    """Verdict of one paired comparison under the selection gate, with its reasons."""
    violations = constraint_violations(report, gate)
    if violations:
        return "REJECTED", violations
    gaps = evidence_gaps(report, gate)
    if gaps:
        return "NEEDS_MORE_EVIDENCE", gaps
    if report.dataset.get("split") == "dev":
        return "NEEDS_MORE_EVIDENCE", ["DEV alone cannot establish SELECTION eligibility"]
    return "ELIGIBLE_FOR_RELEASE_CHECK", []


def decide(
    round_id: str,
    champion_sha: str,
    verdicts: list[CandidateVerdict],
    changed_lines: dict[str, int],
    *,
    gate: SelectionGate = _DEFAULT_GATE,
    reports: dict[str, PairedReport] | None = None,
) -> SelectionDecision:
    eligible = [v for v in verdicts if v.eligible]
    if not eligible:
        return SelectionDecision(
            objective=gate.objective,
            round_id=round_id,
            champion_sha=champion_sha,
            decision="NO_CHANGE",
            winner_proposal_id=None,
            winner_sha=None,
            rationale="no candidate passed every constraint with a convincing improvement; "
            "the champion stays",
            verdicts=verdicts,
        )

    def rank(verdict: CandidateVerdict) -> float:
        if gate.objective == "quality":
            return verdict.selection_delta_pp or 0.0
        if reports is None or verdict.proposal_id not in reports:
            raise ValueError("A non-quality goal needs the paired SELECTION report")
        return objective_score(reports[verdict.proposal_id], gate)

    winner = min(
        eligible,
        key=lambda v: (
            -rank(v),
            v.cost_multiplier if v.cost_multiplier is not None else 1.0,
            changed_lines.get(v.proposal_id, 0),
            v.proposal_id,
        ),
    )
    measured = (
        describe_gain(reports[winner.proposal_id], gate.objective)
        if reports
        else f"{winner.selection_delta_pp:+.2f} pp, cost {winner.cost_multiplier:.2f}x"
    )
    return SelectionDecision(
        objective=gate.objective,
        round_id=round_id,
        champion_sha=champion_sha,
        decision="WINNER",
        winner_proposal_id=winner.proposal_id,
        winner_sha=winner.candidate_sha,
        rationale=(
            f"{winner.proposal_id} leads eligible candidates for {gate.objective} on SELECTION. "
            f"Measured {measured}. "
            "It still has to pass the sealed holdout and human review."
        ),
        verdicts=verdicts,
    )
