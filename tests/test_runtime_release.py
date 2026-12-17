"""P23.3 local release controls."""

from __future__ import annotations

from copy import deepcopy
from math import nan

import pytest

from hel.core.util import canonical_json, sha256_text
from hel.evolution.runtime_release import (
    EligibilityEvidence,
    MonitorObservation,
    MonitorPolicy,
    ReviewerApproval,
    RuntimeReleaseError,
    approve,
    create,
    observe,
    replay_drill,
    run_drill,
)


def evidence(*, eligible: bool = True) -> EligibilityEvidence:
    return EligibilityEvidence(
        sha256_text("candidate"),
        sha256_text("parent"),
        sha256_text("experiment"),
        eligible,
        eligible,
        eligible,
        0.0,
        eligible,
        eligible,
        eligible,
        "parent",
        "candidate",
    )


def approval(item: EligibilityEvidence) -> ReviewerApproval:
    digest = sha256_text(
        canonical_json(
            {
                "candidate_sha256": item.candidate_sha256,
                "parent_sha256": item.parent_sha256,
                "experiment_sha256": item.experiment_sha256,
                "static_validated": item.static_validated,
                "dev_verified": item.dev_verified,
                "independent_verified": item.independent_verified,
                "spend_usd": item.spend_usd,
                "p8_replay_matched": item.p8_replay_matched,
                "p10_review_signed": item.p10_review_signed,
                "p11_shadow_gate_passed": item.p11_shadow_gate_passed,
                "parent_configuration_json": item.parent_configuration_json,
                "candidate_configuration_json": item.candidate_configuration_json,
            }
        )
    )
    return ReviewerApproval(
        "reviewer", item.candidate_sha256, digest, "APPROVE", "Evidence checked."
    )


def test_absent_or_mismatched_review_cannot_promote() -> None:
    item = evidence()
    pending = create(item)
    with pytest.raises(RuntimeReleaseError, match="reviewer"):
        approve(pending, ReviewerApproval("", item.candidate_sha256, "x", "APPROVE", "x"))
    with pytest.raises(RuntimeReleaseError, match="different evidence"):
        approve(
            pending,
            ReviewerApproval("reviewer", item.candidate_sha256, "0" * 64, "APPROVE", "x"),
        )
    with pytest.raises(RuntimeReleaseError, match="not eligible"):
        approve(create(evidence(eligible=False)), approval(evidence(eligible=False)))


def test_evidence_rejects_nonfinite_spend_invalid_hash_and_missing_prior_gates() -> None:
    with pytest.raises(RuntimeReleaseError, match="nonnegative"):
        EligibilityEvidence(
            sha256_text("candidate"),
            sha256_text("parent"),
            sha256_text("experiment"),
            True,
            True,
            True,
            nan,
            True,
            True,
            True,
        )
    with pytest.raises(RuntimeReleaseError, match="SHA-256"):
        EligibilityEvidence(
            "bad", sha256_text("parent"), sha256_text("experiment"), True, True, True, 0.0
        )
    item = EligibilityEvidence(
        sha256_text("candidate-gated"),
        sha256_text("parent-gated"),
        sha256_text("experiment-gated"),
        True,
        True,
        True,
        0.0,
        True,
        False,
        True,
    )
    with pytest.raises(RuntimeReleaseError, match="not eligible"):
        approve(create(item), approval(item))


def test_critical_regression_disables_and_restores_exact_parent() -> None:
    item = evidence()
    active = approve(create(item), approval(item))
    before = observe(active, MonitorPolicy(1, 0), MonitorObservation(True, True))
    assert before.state == "OPT_IN"
    disabled = observe(before, MonitorPolicy(1, 0), MonitorObservation(True, False))
    assert disabled.state == "DISABLED"
    assert disabled.active_configuration_sha256 == item.parent_sha256
    assert disabled.approval == active.approval
    with pytest.raises(RuntimeReleaseError, match="opt-in"):
        observe(disabled, MonitorPolicy(1, 0), MonitorObservation(True, True))


def test_drill_replays_and_rejects_resealed_changes() -> None:
    report = run_drill()
    assert replay_drill(report) == report
    assert report["missing_approval_blocked"] is True
    assert report["disabled"]["state"] == "DISABLED"
    tampered = deepcopy(report)
    tampered["disabled"]["active_configuration_sha256"] = "0" * 64
    tampered["sha256"] = sha256_text(
        canonical_json({key: value for key, value in tampered.items() if key != "sha256"})
    )
    with pytest.raises(RuntimeReleaseError, match="replay diverged"):
        replay_drill(tampered)


def test_replay_checks_every_state_transition():
    from dataclasses import replace

    from hel.evolution.runtime_release import replay_record

    item = evidence()
    pending = create(item)
    policy = MonitorPolicy(50, 0)
    active = approve(pending, approval(item))
    stopped = observe(active, policy, MonitorObservation(True, True, True))
    assert replay_record(pending, policy) == "parent"
    assert replay_record(active, policy) == "candidate"
    assert replay_record(stopped, policy) == "parent"
    for forged in (
        replace(active, approval=None),
        replace(stopped, monitor_events=()),
        replace(stopped, state="OPT_IN"),
    ):
        with pytest.raises(RuntimeReleaseError):
            replay_record(forged, policy)
