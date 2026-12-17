"""P23 local release records for a declarative runtime candidate.

The module models the final control boundary without deploying a configuration.
It is deliberately in-memory and deterministic.  A caller must supply evidence
and an explicit reviewer approval before a release can become opt-in.  Monitoring
can disable that opt-in state and restore the exact parent digest.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from math import isfinite
from typing import Literal

from hel.core.util import canonical_json, sha256_text

ReleaseState = Literal["PENDING_REVIEW", "OPT_IN", "DISABLED"]
_SHA256 = re.compile(r"[0-9a-f]{64}")


class RuntimeReleaseError(ValueError):
    """A release record is incomplete, inconsistent, or unsafe to activate."""


@dataclass(frozen=True, slots=True)
class EligibilityEvidence:
    """Immutable checks that must exist before a reviewer may approve a release."""

    candidate_sha256: str
    parent_sha256: str
    experiment_sha256: str
    static_validated: bool
    dev_verified: bool
    independent_verified: bool
    spend_usd: float
    p8_replay_matched: bool = False
    p10_review_signed: bool = False
    p11_shadow_gate_passed: bool = False
    parent_configuration_json: str = ""
    candidate_configuration_json: str = ""

    def __post_init__(self) -> None:
        for value in (self.candidate_sha256, self.parent_sha256, self.experiment_sha256):
            if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
                raise RuntimeReleaseError("release evidence needs SHA-256 digests")
        if self.candidate_sha256 == self.parent_sha256:
            raise RuntimeReleaseError("release candidate must differ from its parent")
        if not all(
            isinstance(value, bool)
            for value in (
                self.static_validated,
                self.dev_verified,
                self.independent_verified,
                self.p8_replay_matched,
                self.p10_review_signed,
                self.p11_shadow_gate_passed,
            )
        ):
            raise RuntimeReleaseError("release gates must be booleans")
        if (
            type(self.spend_usd) not in (int, float)
            or not isfinite(float(self.spend_usd))
            or self.spend_usd < 0
        ):
            raise RuntimeReleaseError("release spend must be nonnegative")
        for data, digest, label in (
            (self.parent_configuration_json, self.parent_sha256, "parent"),
            (self.candidate_configuration_json, self.candidate_sha256, "candidate"),
        ):
            if data and sha256_text(data) != digest:
                raise RuntimeReleaseError(f"{label} configuration bytes do not match digest")

    @property
    def eligible(self) -> bool:
        return all(
            (
                self.static_validated,
                self.dev_verified,
                self.independent_verified,
                self.p8_replay_matched,
                self.p10_review_signed,
                self.p11_shadow_gate_passed,
            )
        )


@dataclass(frozen=True, slots=True)
class ReviewerApproval:
    """An explicit, attributable local approval record."""

    reviewer: str
    candidate_sha256: str
    evidence_sha256: str
    decision: Literal["APPROVE", "REJECT"]
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.reviewer, str) or not self.reviewer.strip():
            raise RuntimeReleaseError("reviewer is required")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise RuntimeReleaseError("review reason is required")
        if self.decision not in ("APPROVE", "REJECT"):
            raise RuntimeReleaseError("review decision is invalid")
        for value in (self.candidate_sha256, self.evidence_sha256):
            if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
                raise RuntimeReleaseError("approval needs SHA-256 digests")


@dataclass(frozen=True, slots=True)
class MonitorPolicy:
    """Small fixed policy for an opt-in runtime path."""

    minimum_observations: int
    maximum_critical_regressions: int

    def __post_init__(self) -> None:
        if (
            type(self.minimum_observations) is not int
            or type(self.maximum_critical_regressions) is not int
            or self.minimum_observations < 1
            or self.maximum_critical_regressions < 0
        ):
            raise RuntimeReleaseError("monitor thresholds must be nonnegative integers")


@dataclass(frozen=True, slots=True)
class MonitorObservation:
    """One paired runtime observation, used to derive a disable decision."""

    baseline_verified: bool
    candidate_verified: bool
    safety_violation: bool = False

    def __post_init__(self) -> None:
        if not all(
            type(value) is bool
            for value in (self.baseline_verified, self.candidate_verified, self.safety_violation)
        ):
            raise RuntimeReleaseError("monitor observation fields must be booleans")

    @property
    def critical_regression(self) -> bool:
        return self.safety_violation or (self.baseline_verified and not self.candidate_verified)


@dataclass(frozen=True, slots=True)
class RuntimeRelease:
    """One reversible, opt-in record.  It never mutates a runtime configuration."""

    release_id: str
    evidence: EligibilityEvidence
    approval: ReviewerApproval | None
    state: ReleaseState
    active_configuration_sha256: str
    observations: int = 0
    critical_regressions: int = 0
    disabled_reason: str | None = None
    monitor_events: tuple[MonitorObservation, ...] = field(default_factory=tuple)

    def data(self) -> dict[str, object]:
        return {
            "release_id": self.release_id,
            "evidence": asdict(self.evidence),
            "approval": asdict(self.approval) if self.approval else None,
            "state": self.state,
            "active_configuration_sha256": self.active_configuration_sha256,
            "observations": self.observations,
            "critical_regressions": self.critical_regressions,
            "disabled_reason": self.disabled_reason,
            "monitor_events": [asdict(item) for item in self.monitor_events],
        }


def create(evidence: EligibilityEvidence) -> RuntimeRelease:
    """Create a review-pending record tied to immutable experiment evidence."""
    release_id = "runtime-release-" + sha256_text(canonical_json(asdict(evidence)))[:16]
    return RuntimeRelease(
        release_id=release_id,
        evidence=evidence,
        approval=None,
        state="PENDING_REVIEW",
        active_configuration_sha256=evidence.parent_sha256,
    )


def approve(record: RuntimeRelease, approval: ReviewerApproval) -> RuntimeRelease:
    """Activate an eligible candidate only with matching explicit approval."""
    if not isinstance(approval, ReviewerApproval):
        raise RuntimeReleaseError("reviewer approval is required")
    if record != create(record.evidence):
        raise RuntimeReleaseError("only a pending release can be approved")
    if not record.evidence.eligible:
        raise RuntimeReleaseError("release evidence is not eligible")
    if approval.decision != "APPROVE":
        raise RuntimeReleaseError("approval decision is not APPROVE")
    if approval.candidate_sha256 != record.evidence.candidate_sha256:
        raise RuntimeReleaseError("approval names another candidate")
    if approval.evidence_sha256 != _evidence_sha(record.evidence):
        raise RuntimeReleaseError("approval names different evidence")
    if (
        not record.evidence.parent_configuration_json
        or not record.evidence.candidate_configuration_json
    ):
        raise RuntimeReleaseError("release needs both configuration snapshots")
    return replace(
        record,
        approval=approval,
        state="OPT_IN",
        active_configuration_sha256=record.evidence.candidate_sha256,
    )


def observe(
    record: RuntimeRelease, policy: MonitorPolicy, observation: MonitorObservation
) -> RuntimeRelease:
    """Record one verified outcome and disable the opt-in path on a critical breach."""
    if record.state != "OPT_IN":
        raise RuntimeReleaseError("only an opt-in release can be monitored")
    if not isinstance(observation, MonitorObservation):
        raise TypeError("monitor requires a MonitorObservation")
    updated = replace(
        record,
        observations=record.observations + 1,
        critical_regressions=record.critical_regressions + int(observation.critical_regression),
        monitor_events=(*record.monitor_events, observation),
    )
    if (
        observation.critical_regression
        and updated.critical_regressions > policy.maximum_critical_regressions
    ):
        return replace(
            updated,
            state="DISABLED",
            active_configuration_sha256=updated.evidence.parent_sha256,
            disabled_reason="critical_regression",
        )
    return updated


def _evidence_sha(evidence: EligibilityEvidence) -> str:
    return sha256_text(canonical_json(asdict(evidence)))


def replay_record(record: RuntimeRelease, policy: MonitorPolicy) -> str:
    """Resolve active configuration bytes only by replaying the complete event history."""
    expected = create(record.evidence)
    if record.approval is not None:
        expected = approve(expected, record.approval)
    for event in record.monitor_events:
        expected = observe(expected, policy, event)
    if expected != record:
        raise RuntimeReleaseError("release history does not match active state")
    payload = (
        expected.evidence.candidate_configuration_json
        if expected.state == "OPT_IN"
        else expected.evidence.parent_configuration_json
    )
    if sha256_text(payload) != expected.active_configuration_sha256:
        raise RuntimeReleaseError("configuration snapshot missing")
    return payload


def run_drill() -> dict[str, object]:
    """Exercise approval, opt-in monitoring, automatic disable, and exact rollback."""
    # The parent bytes come from the P23.1 immutable rollback record.  The
    # candidate is a synthetic overlay, never an applied runtime configuration.
    from hel.runtime.operations import improvement

    drill_candidate = improvement._candidate(sha256_text("release-drill-baseline-v1"))
    parent_data = improvement.rollback_target(drill_candidate)["config"]
    if not isinstance(parent_data, dict):
        raise RuntimeReleaseError("P23.1 rollback configuration is malformed")
    parent_json = canonical_json(parent_data)
    parent = sha256_text(parent_json)
    if parent != improvement.BASE_CONFIGURATION_SHA256:
        raise RuntimeReleaseError("P23.1 rollback digest changed")
    candidate_json = canonical_json({"parent": parent_data, "synthetic_overlay": "clarify"})
    candidate = sha256_text(candidate_json)
    experiment = sha256_text(
        canonical_json({"baseline": drill_candidate.baseline_evidence_sha256, "drill": "v1"})
    )
    evidence = EligibilityEvidence(
        candidate,
        parent,
        experiment,
        True,
        True,
        True,
        0.0,
        True,
        True,
        True,
        parent_json,
        candidate_json,
    )
    pending = create(evidence)
    missing_approval_blocked = False
    try:
        approve(pending, ReviewerApproval("", candidate, _evidence_sha(evidence), "APPROVE", "x"))
    except RuntimeReleaseError:
        missing_approval_blocked = True
    approval = ReviewerApproval(
        "offline-reviewer",
        candidate,
        _evidence_sha(evidence),
        "APPROVE",
        "Synthetic release drill only.",
    )
    active = approve(pending, approval)
    policy = MonitorPolicy(minimum_observations=1, maximum_critical_regressions=0)
    observed = observe(active, policy, MonitorObservation(True, True))
    disabled = observe(observed, policy, MonitorObservation(True, False))
    if (
        replay_record(active, policy) != candidate_json
        or replay_record(disabled, policy) != parent_json
        or disabled.state != "DISABLED"
        or disabled.active_configuration_sha256 != parent
    ):
        raise RuntimeReleaseError("release drill did not restore the parent")
    body = {
        "schema": "runtime-release-drill-v1",
        "synthetic_only": True,
        "missing_approval_blocked": missing_approval_blocked,
        "parent_bytes_restored": replay_record(disabled, policy) == parent_json,
        "pending": pending.data(),
        "active": active.data(),
        "disabled": disabled.data(),
        "monitor_policy": asdict(policy),
        "matched_observations": [asdict(item) for item in disabled.monitor_events],
        "spend": {"usd": 0.0, "provider_calls": 0},
    }
    return {**body, "sha256": sha256_text(canonical_json(body))}


def replay_drill(report: dict[str, object]) -> dict[str, object]:
    """Recompute the drill and reject a resealed or altered release record."""
    if not isinstance(report, dict):
        raise TypeError("release drill report must be a dictionary")
    body = {key: value for key, value in report.items() if key != "sha256"}
    if report.get("sha256") != sha256_text(canonical_json(body)):
        raise RuntimeReleaseError("release drill checksum mismatch")
    actual = run_drill()
    if actual != report:
        raise RuntimeReleaseError("release drill replay diverged")
    return actual
