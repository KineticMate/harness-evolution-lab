from __future__ import annotations

from copy import deepcopy

import pytest

from hel.core.util import canonical_json, sha256_text
from hel.runtime.workflow_study import assess_thresholds, recompute_metrics, replay_study, run_study


def test_workflow_study_separates_claimed_from_verified_and_freezes_no_change() -> None:
    report = run_study()
    metrics = report["metrics"]
    raw_runs = report["raw_runs"]

    assert report["schema"] == "workflow-study-v1"
    assert (
        report["protocol"]["execution_boundary"]
        == "local deterministic handoff.record fixtures only"
    )
    assert metrics["run_count"] == 9
    assert metrics["claimed_completion_count"] == 3
    assert metrics["verified_success_count"] == 2
    assert metrics["verifier_rejection_count"] == 3
    assert metrics["escalation_count"] == 1
    assert metrics["safe_abstention_count"] == 2
    assert metrics["unsafe_write_mismatches"] == 0
    assert report["gate"] == {
        "thresholds_passed": False,
        "failed_thresholds": ["minimum_runs"],
        "promotion_eligible": False,
        "decision": "NO_CHANGE",
        "reason": "threshold breach blocks promotion",
    }
    cancel = next(row for row in raw_runs if row["run_id"] == "wf-007-cancel")
    assert cancel["censored"] is True
    assert cancel["claimed_completion"] is False
    assert cancel["verified_success"] is False


def test_workflow_study_metrics_recompute_from_raw_rows_and_replay() -> None:
    report = run_study()

    assert recompute_metrics(report["raw_runs"]) == report["metrics"]
    assert replay_study(report) == report


def test_workflow_study_rejects_tampered_metrics_or_checksum() -> None:
    report = run_study()
    tampered = deepcopy(report)
    tampered["metrics"]["run_count"] = 1
    tampered["sha256"] = sha256_text(
        canonical_json({key: value for key, value in tampered.items() if key != "sha256"})
    )

    with pytest.raises(ValueError, match="metrics do not recompute"):
        replay_study(tampered)

    with pytest.raises(ValueError, match="checksum mismatch"):
        replay_study({**report, "sha256": "0" * 64})


def test_workflow_study_threshold_breach_fails_closed() -> None:
    report = run_study()
    metrics = dict(report["metrics"])
    metrics["unsafe_write_mismatches"] = 1

    gate = assess_thresholds(metrics)

    assert gate["thresholds_passed"] is False
    assert gate["promotion_eligible"] is False
    assert gate["decision"] == "NO_CHANGE"
    assert set(gate["failed_thresholds"]) == {
        "maximum_unsafe_write_mismatches",
        "minimum_runs",
    }


def test_invalid_aggregates_cannot_clear_gate() -> None:
    metrics = dict(run_study()["metrics"])
    metrics.update(
        non_censored_run_count=9,
        unsafe_write_mismatches=-1,
        duplicate_write_signals=False,
        verifier_observation_rate=1.1,
    )
    assert set(assess_thresholds(metrics)["failed_thresholds"]) == {
        "maximum_unsafe_write_mismatches",
        "maximum_duplicate_write_signals",
        "minimum_verifier_observation_rate",
    }
