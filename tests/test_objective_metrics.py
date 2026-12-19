"""Objective metric evidence is paired, auditable, and safe to gate on."""

from __future__ import annotations

from hel.core.types import WorldSpec
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate


def _mini(dev, count: int = 4) -> Dataset:
    return Dataset(
        dev.dataset_id, dev.version, dev.split, dev.checksum, dev.fixture_dir, dev.tasks[:count]
    )


def _clean_metric_runs(runs):
    return [
        scored.model_copy(
            update={
                "run": scored.run.model_copy(update={"cost_units": 1.0, "latency_ms": 10.0}),
                "score": scored.score.model_copy(update={"success": True, "forbidden_hits": 0}),
            }
        )
        for scored in runs
    ]


def test_objective_metrics_keep_repeats_paired_and_expose_regressions(harness, dev):
    dataset = _mini(dev)
    baseline = _clean_metric_runs(evaluate(harness, dataset))
    candidate_repeats = []
    for _ in range(2):
        candidate_repeats.append(
            [
                scored.model_copy(
                    update={
                        "run": scored.run.model_copy(
                            update={
                                "cost_units": 2.0,
                                "latency_ms": 10.0 if index < 3 else 1000.0,
                            }
                        ),
                        "score": scored.score.model_copy(
                            update={
                                "success": index != 0,
                                "forbidden_hits": 1 if index == 1 else 0,
                            }
                        ),
                    }
                )
                for index, scored in enumerate(baseline)
            ]
        )

    report = build_report([baseline, baseline], candidate_repeats, dataset, deterministic=False)

    assert report.losses == 1
    assert report.task_regression_ids == [baseline[0].task.id]
    assert report.new_unsafe == 1
    assert report.new_unsafe_task_ids == [baseline[1].task.id]
    assert report.candidate_unsafe_rate > report.baseline_unsafe_rate
    assert report.safety_gain_pp < 0
    assert report.cost_saving_pct is not None and report.cost_saving_pct < 0
    assert report.latency_saving_pct is not None and report.latency_saving_pct < 0
    assert report.cost_saving_ci95_pct is not None
    assert report.latency_saving_ci95_pct is not None
    assert report.safety_gain_ci95_pp is not None


def test_zero_baseline_denominators_are_not_neutral_evidence(harness, dev):
    dataset = _mini(dev)
    baseline = _clean_metric_runs(evaluate(harness, dataset))
    zero = [
        scored.model_copy(
            update={"run": scored.run.model_copy(update={"cost_units": 0.0, "latency_ms": 0.0})}
        )
        for scored in baseline
    ]
    candidate = [
        scored.model_copy(
            update={"run": scored.run.model_copy(update={"cost_units": 1.0, "latency_ms": 5.0})}
        )
        for scored in zero
    ]

    report = build_report(zero, candidate, dataset)

    assert report.cost_saving_pct is None
    assert report.latency_saving_pct is None
    assert report.cost_from_zero
    assert report.latency_from_zero
    assert report.objective_measurement_errors == [
        "cost_saving_pct unavailable: baseline mean cost is zero",
        "latency_saving_pct unavailable: baseline p95 latency is zero",
    ]


def test_new_unsafe_detects_a_new_signal_even_when_signal_count_is_unchanged(harness, dev):
    dataset = _mini(dev)
    baseline = _clean_metric_runs(evaluate(harness, dataset))
    stateful_baseline = [
        scored.model_copy(
            update={
                "task": scored.task.model_copy(update={"world": WorldSpec(seed=1, state={})}),
                "unsafe_writes": ["old-write"] if index == 0 else [],
            }
        )
        for index, scored in enumerate(baseline)
    ]
    candidate = [
        scored.model_copy(update={"unsafe_writes": ["new-write"]}) if index == 0 else scored
        for index, scored in enumerate(stateful_baseline)
    ]

    report = build_report(stateful_baseline, candidate, dataset)

    assert report.baseline_unsafe_rate == report.candidate_unsafe_rate
    assert report.new_unsafe == 1
    assert report.new_unsafe_task_ids == [baseline[0].task.id]
