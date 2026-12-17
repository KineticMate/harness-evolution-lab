"""Frozen replay tests for the scoped-memory study."""

import copy

import pytest

from hel.core.util import canonical_json, sha256_text
from hel.runtime.memory_study import replay_study, run_study


def test_study_checks_corrections_staleness_conflicts_and_scope() -> None:
    report = run_study()
    rows = {row["scenario_id"]: row for row in report["scenarios"]}

    assert report["metrics"] == {
        "scenario_count": 5,
        "verified_count": 5,
        "retrieval_precision": 1.0,
        "correction_uptake": 1.0,
        "cross_scope_denials": 1,
        "outcome_changes_vs_baseline": 1,
    }
    assert rows["corrected_preference"]["decision"] == "chat"
    assert rows["corrected_preference"]["retrieved_record_ids"] == ["channel-v2"]
    for row in (
        rows["stale_preference"],
        rows["conflicting_preferences"],
        rows["unavailable_memory"],
        rows["cross_scope_denied"],
    ):
        assert row["decision"] == "clarify"
        assert row["verified"]


def test_study_replay_requires_identical_retrieval_manifests_and_outcomes() -> None:
    report = run_study()
    assert replay_study(report) == report
    changed = copy.deepcopy(report)
    changed["scenarios"][0]["retrieval_manifest"] = "0" * 64
    with pytest.raises(ValueError, match="checksum"):
        replay_study(changed)

    changed_without_hash = {key: value for key, value in changed.items() if key != "sha256"}
    changed["sha256"] = sha256_text(canonical_json(changed_without_hash))
    with pytest.raises(ValueError, match="diverged"):
        replay_study(changed)
