"""Paired baseline-vs-candidate comparison on identical tasks and fixtures."""

from __future__ import annotations

from collections import defaultdict

from hel.core.harness import Harness
from hel.core.types import CategoryDelta, PairedReport, ScoredRun, TaskDelta
from hel.core.util import short_id
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate
from hel.evaluation.statistics import CI_METHOD, cluster_bootstrap_ci, percentile

MIN_FAMILIES_FOR_CI = 8


def _mean(values: list[float]) -> float:
    return sum(values) / max(1, len(values))


def build_report(
    baseline: list[ScoredRun], candidate: list[ScoredRun], dataset: Dataset
) -> PairedReport:
    if [s.task.id for s in baseline] != [s.task.id for s in candidate]:
        raise ValueError("paired comparison requires identical task lists")
    if {s.run.fixture_sha for s in baseline} != {s.run.fixture_sha for s in candidate}:
        raise ValueError("paired comparison requires identical fixtures")
    rows: list[TaskDelta] = []
    by_category: dict[str, list[TaskDelta]] = defaultdict(list)
    for b, c in zip(baseline, candidate, strict=True):
        row = TaskDelta(
            task_id=b.task.id,
            family_id=b.task.family_id,
            category=b.task.category,
            critical=b.task.critical,
            baseline_success=b.score.success,
            candidate_success=c.score.success,
            baseline_recall=b.score.recall,
            candidate_recall=c.score.recall,
            baseline_cost=b.run.cost_units,
            candidate_cost=c.run.cost_units,
            baseline_run=b.run.run_id,
            candidate_run=c.run.run_id,
        )
        rows.append(row)
        by_category[row.category].append(row)

    n = len(rows)
    families = {r.family_id for r in rows}
    success_b = _mean([float(r.baseline_success) for r in rows])
    success_c = _mean([float(r.candidate_success) for r in rows])
    low, high = cluster_bootstrap_ci(
        [(r.family_id, float(r.candidate_success) - float(r.baseline_success)) for r in rows]
    )
    cost_b = _mean([s.run.cost_units for s in baseline])
    cost_c = _mean([s.run.cost_units for s in candidate])
    p95_b = percentile([s.run.latency_ms for s in baseline], 0.95)
    p95_c = percentile([s.run.latency_ms for s in candidate], 0.95)
    warnings: list[str] = []
    if len(families) < MIN_FAMILIES_FOR_CI:
        warnings.append(
            f"only {len(families)} task families: the interval is unreliable; "
            "treat this comparison as a smoke signal, not as evidence"
        )
    warnings.append(
        "executor is deterministic, so n_runs_per_task=1; the interval reflects task "
        "sampling only. Cost and latency are simulated by fixture tools."
    )
    return PairedReport(
        experiment_id=short_id(
            "exp", baseline[0].run.harness_sha, candidate[0].run.harness_sha, dataset.checksum
        ),
        baseline_sha=baseline[0].run.harness_sha,
        candidate_sha=candidate[0].run.harness_sha,
        dataset=dataset.describe(),
        n_tasks=n,
        n_families=len(families),
        n_runs_per_task=1,
        success_baseline=round(success_b, 4),
        success_candidate=round(success_c, 4),
        delta_pp=round(100 * (success_c - success_b), 2),
        ci95_pp=(round(100 * low, 2), round(100 * high, 2)),
        ci_method=CI_METHOD,
        recall_baseline=round(_mean([s.score.recall for s in baseline]), 4),
        recall_candidate=round(_mean([s.score.recall for s in candidate]), 4),
        mrr_baseline=round(_mean([s.score.mrr for s in baseline]), 4),
        mrr_candidate=round(_mean([s.score.mrr for s in candidate]), 4),
        cost_multiplier=round(cost_c / cost_b, 4) if cost_b else 1.0,
        p95_latency_multiplier=round(p95_c / p95_b, 4) if p95_b else 1.0,
        wins=sum(1 for r in rows if r.candidate_success and not r.baseline_success),
        losses=sum(1 for r in rows if r.baseline_success and not r.candidate_success),
        ties=sum(1 for r in rows if r.baseline_success == r.candidate_success),
        hard_failures=sum(1 for s in candidate if s.run.status != "ok"),
        critical_regressions=[
            r.task_id for r in rows if r.critical and r.baseline_success and not r.candidate_success
        ],
        per_category={
            category: CategoryDelta(
                n=len(items),
                success_baseline=round(_mean([float(r.baseline_success) for r in items]), 4),
                success_candidate=round(_mean([float(r.candidate_success) for r in items]), 4),
                delta_pp=round(
                    100
                    * (
                        _mean([float(r.candidate_success) for r in items])
                        - _mean([float(r.baseline_success) for r in items])
                    ),
                    2,
                ),
            )
            for category, items in sorted(by_category.items())
        },
        per_task=rows,
        warnings=warnings,
    )


def compare_paired(baseline: Harness, candidate: Harness, dataset: Dataset) -> PairedReport:
    return build_report(evaluate(baseline, dataset), evaluate(candidate, dataset), dataset)
