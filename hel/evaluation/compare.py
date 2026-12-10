"""Paired baseline-vs-candidate comparison on identical tasks and fixtures."""

from __future__ import annotations

from collections import defaultdict

from hel.core.adapter import get_adapter
from hel.core.harness import Harness
from hel.core.types import CategoryDelta, PairedReport, ScoredRun, StratumDelta, TaskDelta
from hel.core.util import short_id
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate_repeats
from hel.evaluation.statistics import CI_METHOD, cluster_bootstrap_ci, percentile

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
    for repeat in (*base, *cand):
        if [s.task.id for s in repeat] != [s.task.id for s in base[0]]:
            raise ValueError("paired comparison requires identical task lists")
    all_runs = [s for repeat in (*base, *cand) for s in repeat]
    if len({s.run.fixture_sha for s in all_runs}) != 1:
        raise ValueError("paired comparison requires identical fixtures")

    def rate(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([float(r[index].score.success) for r in repeats])

    def recall(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([r[index].score.recall for r in repeats])

    def cost(repeats: list[list[ScoredRun]], index: int) -> float:
        return _mean([r[index].run.cost_units for r in repeats])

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
    warnings: list[str] = []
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
        hard_failures=sum(1 for s in cand_runs if s.run.status != "ok"),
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
