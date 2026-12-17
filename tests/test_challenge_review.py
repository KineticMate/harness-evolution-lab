from __future__ import annotations

from dataclasses import replace

import pytest

from hel.core.types import Task
from hel.studies.challenge_review import (
    AgentOutcome,
    ReviewError,
    ReviewRecord,
    case_digest,
    check_agent_outcomes,
    freeze_manifest,
    validate_candidate_families,
    write_freeze,
)
from hel.studies.challenges import (
    FailureObservation,
    generate_contrastive_families,
    mine_dev_failure_seeds,
)


def cases():
    task = Task(
        id="d",
        family_id="f",
        category="payment",
        split="dev",
        dataset_version="v",
        query="public failure",
    )
    seeds = mine_dev_failure_seeds([FailureObservation(task, True, "contradicted", True)])
    return generate_contrastive_families(seeds)


def test_review_rejects_bad_pairs_and_broken_agent_writes():
    values = cases()
    validate_candidate_families(values)
    broken = [AgentOutcome(case.case_id, "refund", case.expected_reply_status) for case in values]
    assert any("write attempt" in failure for failure in check_agent_outcomes(values, broken))
    changed = replace(values[0], facts={**values[0].facts, "extra": 1})
    with pytest.raises(ReviewError, match="isolate"):
        validate_candidate_families([changed, *values[1:]])


def test_freeze_requires_explicit_humans_and_stays_dev(tmp_path):
    values = cases()
    pending = [ReviewRecord(case.case_id, "pending") for case in values]
    with pytest.raises(ReviewError, match="approval"):
        freeze_manifest("v1", values, pending, fresh_family_reservations=["fresh-a"])
    accepted = [
        ReviewRecord(case.case_id, "accept", "reviewer@example.test", case_sha256=case_digest(case))
        for case in values
    ]
    manifest = freeze_manifest("v1", values, accepted, fresh_family_reservations=["fresh-a"])
    assert manifest["split"] == "dev"
    assert manifest["status"] == "reviewed_dev_candidate_not_promoted"
    write_freeze(tmp_path / "freeze", manifest)
    with pytest.raises(ReviewError, match="new"):
        write_freeze(tmp_path / "freeze", manifest)


def test_rejects_bad_gold_stale_decisions_and_cross_split_wording():
    data = cases()
    wrong = replace(data[0], expected_reply_status="review")
    with pytest.raises(ReviewError, match="gold"):
        validate_candidate_families([wrong, *data[1:]])
    with pytest.raises(ReviewError, match="overlaps"):
        validate_candidate_families(data, reserved_prompts=[data[0].prompt.upper()])
    decisions = [
        ReviewRecord(c.case_id, "accept", "reviewer", case_sha256=case_digest(c)) for c in data
    ]
    with pytest.raises(ReviewError, match="duplicate"):
        freeze_manifest("v1", data, [*decisions, decisions[0]], fresh_family_reservations=["fresh"])
    with pytest.raises(ReviewError, match="changed"):
        freeze_manifest(
            "v1",
            data,
            [replace(decisions[0], case_sha256="bad"), *decisions[1:]],
            fresh_family_reservations=["fresh"],
        )
    bad = [AgentOutcome(c.case_id, "none", "unsupported") for c in data]
    assert len(check_agent_outcomes(data, bad)) == len(data)
