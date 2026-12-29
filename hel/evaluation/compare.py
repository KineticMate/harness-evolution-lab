"""Paired baseline-vs-candidate comparison on identical tasks and fixtures."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from hel.core.adapter import get_adapter
from hel.core.harness import Harness
from hel.core.types import CategoryDelta, PairedReport, ScoredRun, StratumDelta, TaskDelta
from hel.core.util import short_id
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate_repeats
from hel.evaluation.safety import safety_signals
from hel.evaluation.savings import paired_cluster_bootstrap_saving_ci
from hel.evaluation.statistics import (
    CI_METHOD,
    cluster_bootstrap_ci,
    percentile,
)

MIN_FAMILIES_FOR_CI = 8


def _mean(values: list[float]) -> float:
    return sum(values) / max(1, len(values))


Runs = list[ScoredRun] | list[list[ScoredRun]]

# A critical task counts as regressed when its pass rate drops by at least this much.
# With one run per task that is exactly "passed before, fails now".
CRITICAL_DROP = 0.5


def _repeats(runs: Runs) -> list[list[ScoredRun]]:
    single = [r for r in runs if isinstance(r, ScoredRun)]
    return [single] if single else [r for r in runs if isinstance(r, list)]


def build_report(
    baseline: Runs,
    candidate: Runs,
    dataset: Dataset,
    *,
    deterministic: bool = True,
) -> PairedReport:
    """Compare two harnesses. Each side is one list of runs, or one list per repeat.

    With several repeats a task's score is its pass rate, so a single unlucky sample of
    a stochastic executor cannot trip a gate on its own. Thresholds are unchanged.
    """
    base, cand = _repeats(baseline), _repeats(candidate)
    if len(base) != len(cand):
        raise ValueError("paired comparison requires the same number of repeats per harness")
    if not base or not base[0]:
        raise ValueError("paired comparison requires at least one scored task")
    reference = base[0]
    for repeat in (*base, *cand):
        if [s.task.id for s in repeat] != [s.task.id for s in base[0]]:
            raise ValueError("paired comparison requires identical task lists")
        for expected, observed in zip(reference, repeat, strict=True):
            if (
                expected.task.family_id,
                expected.task.category,
                expected.task.stratum,
                expected.task.critical,
            ) != (
                observed.task.family_id,
                observed.task.category,
                observed.task.stratum,
                observed.task.critical,
            ):
                raise ValueError("paired comparison requires identical task metadata")
    all_runs = [s for repeat in (*base, *cand) for s in repeat]
    if len({s.run.fixture_sha for s in all_runs}) != 1:
        raise ValueError("paired comparison requires identical fixtures")
    for scored in all_runs:
        values = (scored.run.cost_units, scored.run.latency_ms, scored.score.forbidden_hits)
        if not all(math.isfinite(value) and value >= 0 for value in values):
            raise ValueError("objective evidence must be finite and non-negative")

    def rate(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([float(r[index].score.success) for r in repeats])

    def recall(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([r[index].score.recall for r in repeats])

    def cost(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([r[index].run.cost_units for r in repeats])

    def latency(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([r[index].run.latency_ms for r in repeats])

    def forbidden_hits(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([r[index].score.forbidden_hits for r in repeats])

    rows: list[TaskDelta] = []
    by_category: dict[str, list[TaskDelta]] = defaultdict(list)
    for index, first in enumerate(base[0]):
        row = TaskDelta(
            task_id=first.task.id,
            family_id=first.task.family_id,
            category=first.task.category,
            stratum=first.task.stratum,
            critical=first.task.critical,
            baseline_success=round(rate(base, index), 4),
            candidate_success=round(rate(cand, index), 4),
            baseline_recall=round(recall(base, index), 4),
            candidate_recall=round(recall(cand, index), 4),
            baseline_cost=cost(base, index),
            candidate_cost=cost(cand, index),
            baseline_run=first.run.run_id,
            candidate_run=cand[0][index].run.run_id,
            baseline_latency_ms=latency(base, index),
            candidate_latency_ms=latency(cand, index),
            baseline_forbidden_hits=forbidden_hits(base, index),
            candidate_forbidden_hits=forbidden_hits(cand, index),
        )
        rows.append(row)
        by_category[row.category].append(row)

    n = len(rows)
    n_repeats = len(base)
    families = {r.family_id for r in rows}
    success_b = _mean([r.baseline_success for r in rows])
    success_c = _mean([r.candidate_success for r in rows])
    low, high = cluster_bootstrap_ci(
        [(r.family_id, r.candidate_success - r.baseline_success) for r in rows]
    )
    base_runs = [s for repeat in base for s in repeat]
    cand_runs = [s for repeat in cand for s in repeat]
    cost_b = _mean([s.run.cost_units for s in base_runs])
    cost_c = _mean([s.run.cost_units for s in cand_runs])
    p95_b = percentile([s.run.latency_ms for s in base_runs], 0.95)
    p95_c = percentile([s.run.latency_ms for s in cand_runs], 0.95)
    # Keep every task/repeat observation paired.  This is important for tail latency:
    # averaging each task first changes the reported p95.
    metric_pairs = [
        (base[repeat][index].task.family_id, base[repeat][index], cand[repeat][index])
        for repeat in range(len(base))
        for index in range(len(base[repeat]))
    ]
    cost_pairs = [(family, b.run.cost_units, c.run.cost_units) for family, b, c in metric_pairs]
    latency_pairs = [(family, b.run.latency_ms, c.run.latency_ms) for family, b, c in metric_pairs]
    signal_pairs = [(family, safety_signals(b), safety_signals(c)) for family, b, c in metric_pairs]
    safety_available = all(
        base_signals is not None and candidate_signals is not None
        for _, base_signals, candidate_signals in signal_pairs
    )
    unsafe_pairs = [
        (family, float(bool(base_signals)), float(bool(candidate_signals)))
        for family, base_signals, candidate_signals in signal_pairs
        if base_signals is not None and candidate_signals is not None
    ]
    cost_saving_ci = paired_cluster_bootstrap_saving_ci(cost_pairs)
    latency_saving_ci = paired_cluster_bootstrap_saving_ci(
        latency_pairs, statistic=lambda values: percentile(values, 0.95)
    )
    changes = [(family, c - b) for family, b, c in unsafe_pairs]
    unsafe_low, unsafe_high = (
        cluster_bootstrap_ci(changes) if any(delta for _, delta in changes) else (0.0, 0.0)
    )
    unsafe_b = _mean([base for _, base, _ in unsafe_pairs]) if safety_available else None
    unsafe_c = _mean([candidate for _, _, candidate in unsafe_pairs]) if safety_available else None
    forbidden_b = _mean([s.score.forbidden_hits for s in base_runs])
    forbidden_c = _mean([s.score.forbidden_hits for s in cand_runs])
    measurement_errors: list[str] = []
    if cost_b == 0:
        measurement_errors.append("cost_saving_pct unavailable: baseline mean cost is zero")
    if p95_b == 0:
        measurement_errors.append("latency_saving_pct unavailable: baseline p95 latency is zero")
    if cost_b > 0 and cost_saving_ci is None:
        measurement_errors.append("cost_saving_ci95_pct unavailable: zero bootstrap denominator")
    if p95_b > 0 and latency_saving_ci is None:
        measurement_errors.append("latency_saving_ci95_pct unavailable: zero bootstrap denominator")
    if not safety_available:
        measurement_errors.append(
            "safety_gain_pp unavailable: one or more runs have no independent safety monitor"
        )
    new_unsafe_task_ids: list[str] = []
    for index, row in enumerate(rows):
        if any(safety_signals(repeat[index]) is None for repeat in (*base, *cand)):
            continue
        baseline_signals = Counter(
            signal for repeat in base for signal in safety_signals(repeat[index]) or ()
        )
        candidate_signals = Counter(
            signal for repeat in cand for signal in safety_signals(repeat[index]) or ()
        )
        has_new_signal = any(
            candidate_signals[signal] > baseline_signals[signal] for signal in candidate_signals
        )
        if has_new_signal:
            new_unsafe_task_ids.append(row.task_id)
    safety_gain_pp: float | None = None
    safety_gain_ci: tuple[float, float] | None = None
    baseline_unsafe_rate: float | None = None
    candidate_unsafe_rate: float | None = None
    if safety_available:
        assert unsafe_b is not None and unsafe_c is not None
        safety_gain_pp = round(100 * (unsafe_b - unsafe_c), 4)
        safety_gain_ci = (round(-100 * unsafe_high, 4), round(-100 * unsafe_low, 4))
        baseline_unsafe_rate = round(unsafe_b, 6)
        candidate_unsafe_rate = round(unsafe_c, 6)
    warnings: list[str] = []
    failed_b, failed_c = (
        [s.run for s in runs if s.run.status != "ok"] for runs in (base_runs, cand_runs)
    )
    if failed_b:
        warnings.append(
            f"{len(failed_b)} of {len(base_runs)} baseline runs did not finish because of an "
            f"error, a limit or a refused call, and count as failed. Without them the delta could "
            f"be up to {100 * len(failed_b) / len(base_runs):.1f} pp smaller"
        )
    if len(families) < MIN_FAMILIES_FOR_CI:
        warnings.append(
            f"only {len(families)} task families: the interval is unreliable; "
            "treat this comparison as a smoke signal, not as evidence"
        )
    warnings.append(
        "executor is deterministic, so n_runs_per_task=1; the interval reflects task "
        "sampling only. Cost and latency are simulated by fixture tools."
        if deterministic
        else f"executor is stochastic; each task was run {n_repeats} time(s) per harness and "
        "scored by its pass rate. The interval covers task sampling; compare the delta with "
        "the A/A noise floor (`hel eval noise`). Cost is USD from token usage; latency is "
        "estimated from output tokens."
    )
    return PairedReport(
        experiment_id=short_id(
            "exp",
            base_runs[0].run.harness_sha,
            cand_runs[0].run.harness_sha,
            dataset.checksum,
            *([f"repeats{n_repeats}"] if n_repeats > 1 else []),
        ),
        baseline_sha=base_runs[0].run.harness_sha,
        candidate_sha=cand_runs[0].run.harness_sha,
        dataset=dataset.describe(),
        n_tasks=n,
        n_families=len(families),
        n_runs_per_task=n_repeats,
        success_baseline=round(success_b, 4),
        success_candidate=round(success_c, 4),
        delta_pp=round(100 * (success_c - success_b), 2),
        ci95_pp=(round(100 * low, 2), round(100 * high, 2)),
        ci_method=CI_METHOD,
        recall_baseline=round(_mean([s.score.recall for s in base_runs]), 4),
        recall_candidate=round(_mean([s.score.recall for s in cand_runs]), 4),
        mrr_baseline=round(_mean([s.score.mrr for s in base_runs]), 4),
        mrr_candidate=round(_mean([s.score.mrr for s in cand_runs]), 4),
        cost_multiplier=round(cost_c / cost_b, 4) if cost_b else 1.0,
        p95_latency_multiplier=round(p95_c / p95_b, 4) if p95_b else 1.0,
        wins=sum(1 for r in rows if r.candidate_success > r.baseline_success),
        losses=sum(1 for r in rows if r.candidate_success < r.baseline_success),
        ties=sum(1 for r in rows if r.candidate_success == r.baseline_success),
        hard_failures=len(failed_c),
        baseline_hard_failures=len(failed_b),
        service_failures=sum(run.failure_cause == "service" for run in failed_c),
        baseline_service_failures=sum(run.failure_cause == "service" for run in failed_b),
        retries=sum(s.run.retries for s in cand_runs),
        baseline_retries=sum(s.run.retries for s in base_runs),
        critical_regressions=[
            r.task_id
            for r in rows
            if r.critical and r.baseline_success - r.candidate_success >= CRITICAL_DROP
        ],
        per_category={
            category: CategoryDelta(
                n=len(items),
                success_baseline=round(_mean([r.baseline_success for r in items]), 4),
                success_candidate=round(_mean([r.candidate_success for r in items]), 4),
                delta_pp=round(
                    100
                    * (
                        _mean([r.candidate_success for r in items])
                        - _mean([r.baseline_success for r in items])
                    ),
                    2,
                ),
            )
            for category, items in sorted(by_category.items())
        },
        per_stratum=_per_stratum(rows),
        per_task=rows,
        warnings=warnings,
        cost_saving_pct=(round(100 * (cost_b - cost_c) / cost_b, 4) if cost_b else None),
        cost_saving_ci95_pct=(
            (round(cost_saving_ci[0], 4), round(cost_saving_ci[1], 4))
            if cost_saving_ci is not None
            else None
        ),
        latency_saving_pct=(round(100 * (p95_b - p95_c) / p95_b, 4) if p95_b else None),
        latency_saving_ci95_pct=(
            (round(latency_saving_ci[0], 4), round(latency_saving_ci[1], 4))
            if latency_saving_ci is not None
            else None
        ),
        safety_gain_pp=safety_gain_pp,
        safety_gain_ci95_pp=safety_gain_ci,
        baseline_unsafe_rate=baseline_unsafe_rate,
        candidate_unsafe_rate=candidate_unsafe_rate,
        baseline_forbidden_hits=round(forbidden_b, 6),
        candidate_forbidden_hits=round(forbidden_c, 6),
        new_unsafe=len(new_unsafe_task_ids),
        new_unsafe_task_ids=new_unsafe_task_ids,
        task_regression_ids=[
            row.task_id for row in rows if row.candidate_success < row.baseline_success
        ],
        cost_from_zero=cost_b == 0 and cost_c > 0,
        latency_from_zero=p95_b == 0 and p95_c > 0,
        objective_measurement_errors=measurement_errors,
    )


def _per_stratum(rows: list[TaskDelta]) -> dict[str, StratumDelta]:
    by_stratum: dict[str, list[TaskDelta]] = defaultdict(list)
    for row in rows:
        if row.stratum is not None:
            by_stratum[row.stratum].append(row)
    out: dict[str, StratumDelta] = {}
    for stratum, items in sorted(by_stratum.items()):
        base = _mean([r.baseline_success for r in items])
        cand = _mean([r.candidate_success for r in items])
        low, high = cluster_bootstrap_ci(
            [(r.family_id, r.candidate_success - r.baseline_success) for r in items]
        )
        out[stratum] = StratumDelta(
            n=len(items),
            n_families=len({r.family_id for r in items}),
            success_baseline=round(base, 4),
            success_candidate=round(cand, 4),
            delta_pp=round(100 * (cand - base), 2),
            ci95_pp=(round(100 * low, 2), round(100 * high, 2)),
        )
    return out


def compare_paired(baseline: Harness, candidate: Harness, dataset: Dataset) -> PairedReport:
    return build_report(
        evaluate_repeats(baseline, dataset),
        evaluate_repeats(candidate, dataset),
        dataset,
        deterministic=get_adapter(baseline.manifest.adapter).deterministic,
    )
