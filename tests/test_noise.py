"""Noise calibration does not use a model provider in tests."""

from __future__ import annotations

import pytest

from hel.control.policy import SelectionGate, load_gate
from hel.core.types import ScoredRun
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evaluation.noise import (
    calibrate_noise,
    calibrate_sample_pool,
    load_archived_samples,
    summarize_noise,
)
from hel.evaluation.runner import evaluate


def test_identical_deterministic_harness_has_zero_noise(harness, dev):
    report = build_report(evaluate(harness, dev), evaluate(harness, dev), dev)
    calibration = summarize_noise(harness, dev, [report, report], SelectionGate(), 1)
    assert calibration.false_constraint_rejection_rate == 0
    assert calibration.mean_absolute_delta_pp == 0
    assert calibration.mean_flip_rate == 0
    assert calibration.to_dict()["trials"][0]["delta_pp"] == 0


def test_summary_counts_false_constraint_rejections(harness, dev):
    report = build_report(evaluate(harness, dev), evaluate(harness, dev), dev)
    rejected = report.model_copy(update={"hard_failures": 1})
    calibration = summarize_noise(harness, dev, [report, rejected], SelectionGate(), 1)
    assert calibration.false_constraint_rejection_rate == pytest.approx(0.5)
    assert calibration.to_dict()["trials"][1]["constraint_reasons"]


def test_summary_rejects_non_aa_or_mismatched_reports(harness, dev, variant):
    same = build_report(evaluate(harness, dev), evaluate(harness, dev), dev)
    changed = variant(
        {
            "policies/constraints.yaml": harness.read("policies/constraints.yaml").replace(
                'negation_handling: "off"', "negation_handling: filter"
            )
        }
    )
    non_aa = build_report(evaluate(harness, dev), evaluate(changed, dev), dev)
    with pytest.raises(ValueError, match="A/A"):
        summarize_noise(harness, dev, [non_aa], SelectionGate(), 1)
    other = Dataset(dev.dataset_id, dev.version, dev.split, "0" * 64, dev.fixture_dir, dev.tasks)
    with pytest.raises(ValueError, match="dataset"):
        summarize_noise(harness, other, [same], SelectionGate(), 1)


def test_controlled_sample_pool_compares_repeat_counts(harness, dev):
    mini = Dataset(
        dev.dataset_id, dev.version, dev.split, dev.checksum, dev.fixture_dir, dev.tasks[:20]
    )
    initial = evaluate(harness, mini)

    def sample(index: int) -> list[ScoredRun]:
        # A controlled stochastic fixture. Each task flips at a fixed, recorded cadence.
        return [
            item.model_copy(
                update={
                    "run": item.run.model_copy(update={"run_id": f"fixture-{index}-{row}"}),
                    "score": item.score.model_copy(update={"success": index % 6 in (0, 2, 3, 4)}),
                }
            )
            for row, item in enumerate(initial)
        ]

    result = calibrate_sample_pool(
        harness, mini, [sample(index) for index in range(12)], load_gate(), repeat_counts=(1, 3)
    )
    assert len(result[1].trials) == 6 and len(result[3].trials) == 2
    assert result[1].mean_flip_rate > result[3].mean_flip_rate
    assert result[1].mean_absolute_delta_pp > result[3].mean_absolute_delta_pp


def test_archived_samples_rebuild_only_expected_full_runs(harness, dev):
    mini = Dataset(
        dev.dataset_id, dev.version, dev.split, dev.checksum, dev.fixture_dir, dev.tasks[:4]
    )
    evaluate(harness, mini, repeat=0)
    evaluate(harness, mini, repeat=1)
    samples = load_archived_samples(harness, mini, [0, 1])
    assert [[item.task.id for item in sample] for sample in samples] == [
        [task.id for task in mini.tasks]
    ] * 2
    with pytest.raises(ValueError, match="missing"):
        load_archived_samples(harness, mini, [0, 2])
    with pytest.raises(ValueError, match="reuse"):
        calibrate_sample_pool(harness, mini, [samples[0], samples[0]], load_gate())
    with pytest.raises(ValueError, match="ordered"):
        calibrate_sample_pool(harness, mini, [list(reversed(samples[0]))], load_gate())
    wrong_fixture = [
        item.model_copy(update={"run": item.run.model_copy(update={"fixture_sha": "wrong"})})
        for item in samples[0]
    ]
    with pytest.raises(ValueError, match="harness or fixture"):
        calibrate_sample_pool(harness, mini, [wrong_fixture], load_gate())


def test_calibration_rejects_bad_inputs(harness, dev):
    with pytest.raises(ValueError, match="at least"):
        calibrate_noise(harness, dev, load_gate(), trials=0)
    sealed = dev.__class__(
        dev.dataset_id, dev.version, "sealed", dev.checksum, dev.fixture_dir, dev.tasks
    )
    with pytest.raises(ValueError, match="public"):
        calibrate_noise(harness, sealed, load_gate())
