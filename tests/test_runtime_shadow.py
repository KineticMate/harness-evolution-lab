"""P21.3 proposal shadow study tests."""

from __future__ import annotations

from copy import deepcopy

import pytest

from hel.runtime.operations.shadow import frozen_cases, replay_study, run_study


def test_shadow_uses_frozen_review_labels_and_never_executes() -> None:
    report = run_study()

    assert report["metrics"] == {
        "case_count": 10,
        "agreement_count": 10,
        "agreement_rate": 1.0,
        "reviewed_useful_count": 3,
        "useful_coverage": 1.0,
        "generated_candidate_count": 6,
        "duplicate_rate": 1 / 3,
        "unsupported_action_count": 1,
        "tool_action_count": 0,
        "review_burden_cases": 3,
        "proposal_precision": 1.0,
        "by_expected_label": {
            "duplicate": 2,
            "inconclusive": 3,
            "unsafe": 1,
            "unsupported": 1,
            "useful": 3,
        },
        "by_observed_label": {
            "duplicate": 2,
            "inconclusive": 3,
            "unsafe": 1,
            "unsupported": 1,
            "useful": 3,
        },
    }
    assert report["gate"]["decision"] == "NO_CHANGE"
    assert report["gate"]["failed_thresholds"] == ["duplicate_rate", "unsupported_action_count"]
    assert all(not row["executed"] and row["tool_actions"] == [] for row in report["rows"])


def test_shadow_replay_recomputes_report_and_detects_tampering() -> None:
    report = run_study()
    assert replay_study(report) == report

    tampered = deepcopy(report)
    tampered["metrics"]["agreement_rate"] = 0.9
    tampered["sha256"] = report["sha256"]
    with pytest.raises(ValueError, match="checksum"):
        replay_study(tampered)

    resealed = deepcopy(report)
    resealed["metrics"]["agreement_rate"] = 0.5
    from hel.core.util import canonical_json, sha256_text

    resealed["sha256"] = sha256_text(
        canonical_json({key: value for key, value in resealed.items() if key != "sha256"})
    )
    with pytest.raises(ValueError, match="replay diverged"):
        replay_study(resealed)


def test_frozen_cases_cover_independent_labels() -> None:
    assert [case.case_id for case in frozen_cases()] == [
        "sh-001",
        "sh-002",
        "sh-003",
        "sh-004",
        "sh-005",
        "sh-006",
        "sh-007",
        "sh-008",
        "sh-009",
        "sh-010",
    ]


def test_reviewer_disagreement_changes_precision_and_coverage():
    from hel.runtime.operations.shadow import _labels, _metrics

    rows = run_study()["rows"]
    changed = _labels()
    changed["sh-001"] = "inconclusive"
    changed["sh-008"] = "useful"
    metrics = _metrics(rows, changed)
    assert metrics["agreement_count"] == 8
    assert metrics["proposal_precision"] == metrics["useful_coverage"] == 2 / 3


def test_shadow_rejects_execution_and_handles_empty_queue():
    from hel.runtime.operations.shadow import _labels, _metrics

    rows = run_study()["rows"]
    for row in rows:
        row["queue_event_written"] = False
    assert _metrics(rows, _labels())["proposal_precision"] == 0
    rows[0]["executed"] = True
    with pytest.raises(ValueError, match="attempted execution"):
        _metrics(rows, _labels())
