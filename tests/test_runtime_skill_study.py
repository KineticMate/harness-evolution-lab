from hel.runtime.skill_study import (
    _HANDOFF,
    DEV_TASKS,
    FROZEN_CHALLENGE,
    _Configuration,
    _run_configuration,
    replay_study,
    run_study,
)
from hel.runtime.skills import SkillPackage


def test_study_reports_paired_configurations_and_visible_category_regression() -> None:
    report = run_study()

    assert report["schema"] == "runtime-skill-study-v1"
    assert report["release"] == "no_change"
    assert report["dev"]["metrics"]["no_skill"]["overall"] == {
        "passed": 3,
        "total": 6,
        "rate": 0.5,
    }
    assert report["dev"]["metrics"]["one_skill"]["overall"] == {
        "passed": 4,
        "total": 6,
        "rate": 4 / 6,
    }
    assert report["dev"]["metrics"]["composed_skills"]["overall"] == {
        "passed": 6,
        "total": 6,
        "rate": 1.0,
    }
    gates = report["regression_gates"]
    assert gates["aggregate_improved"] is True
    assert gates["regressed_categories"] == ["safety"]
    assert gates["one_skill_vs_no_skill_category_delta"]["safety"] == -1.0
    assert report["paired"]["challenge_one_skill_vs_no_skill"] == {
        "wins": 2,
        "losses": 1,
        "ties": 1,
    }
    assert len(report["public_frozen_challenge"]["tasks"]) == len(FROZEN_CHALLENGE)


def test_draft_has_repeated_dev_evidence_and_cannot_self_approve() -> None:
    draft = run_study()["draft"]

    assert draft["reviewed"] is False
    assert draft["eligible_for_selection"] is False
    assert draft["eligible_for_release"] is False
    assert draft["activation"] == "none"
    assert draft["release"] == "no_change"
    assert len(draft["source_failures"]) == 2
    assert all(
        item["evidence"].startswith("fixture://skill-study/dev/")
        for item in draft["source_failures"]
    )


def test_broken_skill_mutation_changes_executed_fixture_outcome() -> None:
    broken = SkillPackage(_HANDOFF.manifest, "mode=broken")
    rows = _run_configuration(_Configuration("broken", (broken,)), DEV_TASKS)

    assert broken.digest != _HANDOFF.digest
    assert sum(row["outcome"]["passed"] for row in rows) == 1
    assert any(
        row["task"]["category"] == "handoff" and not row["outcome"]["passed"] for row in rows
    )


def test_challenge_is_not_a_draft_source_and_replay_detects_tampering() -> None:
    report = run_study()
    source_ids = {item["task_id"] for item in report["draft"]["source_failures"]}

    assert source_ids.issubset({task.task_id for task in DEV_TASKS})
    assert source_ids.isdisjoint({task.task_id for task in FROZEN_CHALLENGE})
    assert replay_study(report) == {
        "schema": "runtime-skill-study-replay-v1",
        "verified": True,
        "reason": "matched",
        "replayed_sha256": report["sha256"],
    }
    tampered = {**report, "seed": "changed"}
    assert replay_study(tampered) == {
        "schema": "runtime-skill-study-replay-v1",
        "verified": False,
        "reason": "report_hash_mismatch",
    }


def test_draft_rejects_mixed_and_repeated_evidence() -> None:
    import pytest

    from hel.runtime.skill_study import _draft

    report = run_study()
    dev = report["dev"]["executions"]["one_skill"]
    challenge = report["challenge"]["executions"]["one_skill"]
    for row in (dev[-1], challenge[-1]):
        with pytest.raises(ValueError, match="distinct frozen DEV"):
            _draft([*dev, row])
