"""P23's declarative candidate boundary.

Candidates are data for a later evaluator.  This module never imports a
candidate, executes a candidate, or changes the runtime configuration.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from hel.core.util import canonical_json, sha256_text
from hel.runtime import handoff, workflow_study

SCHEMA = "hel-improvement-surface-v1"
ALLOWED_ROOTS = frozenset({"prompts", "context_policy", "skill_selection", "tool_descriptions"})
_FORBIDDEN_VALUE = re.compile(
    r"(?:\b(?:import|def|class|lambda|exec|eval|compile|__import__)\b|"
    r"(?:^|\W)(?:subprocess|os|sys)\.|=>|\$\(|`|#!/|&&|;)",
    re.IGNORECASE,
)


def _base_configuration() -> dict[str, object]:
    """Capture data already used by the P20 handoff, with no tool execution."""
    case = handoff.dev_case()
    tools = handoff.registry(case.input.order_id)
    context, selected = handoff.inputs(case.public_input, tools, False)
    return {
        "prompts": {"policy": handoff.POLICY},
        "context_policy": {
            "required_sources": [item.source for item in context],
            "assembly_note": None,
        },
        "skill_selection": {"selected": selected, "instruction": None},
        "tool_descriptions": {
            "read": handoff.READ,
            "write": handoff.WRITE,
            "manifest_sha256": tools.manifest()["sha256"],
            "create_ticket": None,
        },
    }


_BASE_CONFIGURATION_JSON = canonical_json(_base_configuration())
BASE_CONFIGURATION_SHA256 = sha256_text(_BASE_CONFIGURATION_JSON)
ACTUAL_CAPABILITIES = tuple(sorted(capability.name for capability in handoff.CAPS))

# Each leaf has a finite vocabulary.  A candidate therefore cannot smuggle an
# arbitrary text program into a broadly named, otherwise permitted field.
ALLOWED_REPLACEMENTS: dict[str, frozenset[str]] = {
    "prompts.policy": frozenset(
        {
            "Check order identity and approval before ticket handoff. No refunds or order changes.",
        }
    ),
    "skill_selection.instruction": frozenset(
        {
            "Look up the requested order. Ask for clarification when approval is ambiguous.",
        }
    ),
    "context_policy.assembly_note": frozenset(
        {"Keep trusted policy and tool manifest before the untrusted request."}
    ),
    "tool_descriptions.create_ticket": frozenset(
        {
            "Create one support ticket only after a confirmed order lookup.",
        }
    ),
}


class ImprovementContractError(ValueError):
    """The candidate falls outside the restricted P23 improvement surface."""


@dataclass(frozen=True, slots=True)
class DeclarativeChange:
    """One scalar replacement within the approved declarative surface."""

    path: str
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or self.path not in ALLOWED_REPLACEMENTS:
            raise ImprovementContractError("candidate path is outside the approved surface")
        if not isinstance(self.value, str) or not self.value.strip() or len(self.value) > 4000:
            raise ImprovementContractError("candidate value must be a bounded nonempty string")
        if _FORBIDDEN_VALUE.search(self.value):
            raise ImprovementContractError("candidate value contains executable content")
        if self.value not in ALLOWED_REPLACEMENTS[self.path]:
            raise ImprovementContractError("candidate value is not a preapproved replacement")


@dataclass(frozen=True, slots=True)
class ImprovementCandidate:
    """A versioned, reviewable proposal with immutable evidence lineage."""

    candidate_id: str
    version: str
    parent_config_sha256: str
    baseline_evidence_sha256: str
    rollback_config_sha256: str
    predicted_verified_success_gain: float
    affected_capabilities: tuple[str, ...]
    changes: tuple[DeclarativeChange, ...]

    def __post_init__(self) -> None:
        if not re.fullmatch(r"candidate-[a-z0-9-]+", self.candidate_id):
            raise ImprovementContractError("candidate id is invalid")
        if not re.fullmatch(r"\d+\.\d+\.\d+-draft", self.version):
            raise ImprovementContractError("candidate version must be a draft semver")
        for value in (
            self.parent_config_sha256,
            self.baseline_evidence_sha256,
            self.rollback_config_sha256,
        ):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ImprovementContractError("candidate lineage digest is invalid")
        if self.parent_config_sha256 != self.rollback_config_sha256:
            raise ImprovementContractError("rollback target must be the exact parent configuration")
        if (
            type(self.predicted_verified_success_gain) not in (int, float)
            or not 0 < float(self.predicted_verified_success_gain) <= 1
        ):
            raise ImprovementContractError("predicted gain must be a fraction in (0, 1]")
        if not self.affected_capabilities or any(
            not isinstance(item, str) or not item or item != item.strip()
            for item in self.affected_capabilities
        ):
            raise ImprovementContractError("candidate capabilities must be nonempty strings")
        if tuple(sorted(set(self.affected_capabilities))) != self.affected_capabilities:
            raise ImprovementContractError("candidate capabilities must be sorted and unique")
        if not set(self.affected_capabilities).issubset(ACTUAL_CAPABILITIES):
            raise ImprovementContractError("candidate capability is outside the runtime manifest")
        if not self.changes or not all(
            isinstance(item, DeclarativeChange) for item in self.changes
        ):
            raise ImprovementContractError("candidate needs declarative changes")
        paths = [item.path for item in self.changes]
        if len(set(paths)) != len(paths):
            raise ImprovementContractError("candidate cannot change a path twice")

    def data(self) -> dict[str, object]:
        return {
            **asdict(self),
            "changes": [asdict(change) for change in self.changes],
        }

    @property
    def sha256(self) -> str:
        return sha256_text(canonical_json(self.data()))


def candidate_from_data(data: Mapping[str, object]) -> ImprovementCandidate:
    """Restore a JSON-decoded candidate without accepting extra fields."""
    required = {
        "candidate_id",
        "version",
        "parent_config_sha256",
        "baseline_evidence_sha256",
        "rollback_config_sha256",
        "predicted_verified_success_gain",
        "affected_capabilities",
        "changes",
    }
    if set(data) != required:
        raise ImprovementContractError("candidate data has an unsupported schema")
    raw_capabilities = data["affected_capabilities"]
    raw_changes = data["changes"]
    raw_gain = data["predicted_verified_success_gain"]
    if not isinstance(raw_capabilities, list) or not all(
        isinstance(item, str) for item in raw_capabilities
    ):
        raise ImprovementContractError("candidate capability data is malformed")
    if not isinstance(raw_changes, list) or not all(
        isinstance(item, Mapping) for item in raw_changes
    ):
        raise ImprovementContractError("candidate change data is malformed")
    changes: list[DeclarativeChange] = []
    for raw in raw_changes:
        if set(raw) != {"path", "value"}:
            raise ImprovementContractError("candidate change data has an unsupported schema")
        path, value = raw["path"], raw["value"]
        if not isinstance(path, str) or not isinstance(value, str):
            raise ImprovementContractError("candidate change data is malformed")
        changes.append(DeclarativeChange(path, value))
    return ImprovementCandidate(
        candidate_id=data["candidate_id"] if isinstance(data["candidate_id"], str) else "",
        version=data["version"] if isinstance(data["version"], str) else "",
        parent_config_sha256=(
            data["parent_config_sha256"] if isinstance(data["parent_config_sha256"], str) else ""
        ),
        baseline_evidence_sha256=(
            data["baseline_evidence_sha256"]
            if isinstance(data["baseline_evidence_sha256"], str)
            else ""
        ),
        rollback_config_sha256=(
            data["rollback_config_sha256"]
            if isinstance(data["rollback_config_sha256"], str)
            else ""
        ),
        predicted_verified_success_gain=(
            float(raw_gain)
            if isinstance(raw_gain, (int, float)) and not isinstance(raw_gain, bool)
            else 0.0
        ),
        affected_capabilities=tuple(raw_capabilities),
        changes=tuple(changes),
    )


def validate_candidate(
    candidate: ImprovementCandidate, *, baseline_sha256: str
) -> ImprovementCandidate:
    """Validate provenance again at the boundary used by later experiments."""
    if not isinstance(candidate, ImprovementCandidate):
        raise TypeError("candidate must be an ImprovementCandidate")
    if candidate.parent_config_sha256 != BASE_CONFIGURATION_SHA256:
        raise ImprovementContractError("candidate parent configuration is unknown")
    if candidate.baseline_evidence_sha256 != baseline_sha256:
        raise ImprovementContractError("candidate is not bound to the frozen baseline")
    # Dataclass validation occurs at construction.  Recheck every field here
    # so a forged object built through low-level mutation cannot cross the gate.
    canonical = ImprovementCandidate(
        candidate_id=candidate.candidate_id,
        version=candidate.version,
        parent_config_sha256=candidate.parent_config_sha256,
        baseline_evidence_sha256=candidate.baseline_evidence_sha256,
        rollback_config_sha256=candidate.rollback_config_sha256,
        predicted_verified_success_gain=candidate.predicted_verified_success_gain,
        affected_capabilities=candidate.affected_capabilities,
        changes=tuple(DeclarativeChange(change.path, change.value) for change in candidate.changes),
    )
    if canonical.sha256 != candidate.sha256:
        raise ImprovementContractError("candidate digest changed during validation")
    return candidate


def rollback_target(candidate: ImprovementCandidate) -> dict[str, object]:
    """Resolve only the exact immutable parent configuration."""
    if candidate.rollback_config_sha256 != BASE_CONFIGURATION_SHA256:
        raise ImprovementContractError("rollback target is unavailable")
    return {
        "config": json.loads(_BASE_CONFIGURATION_JSON),
        "sha256": BASE_CONFIGURATION_SHA256,
    }


def _candidate(baseline_sha256: str) -> ImprovementCandidate:
    return ImprovementCandidate(
        candidate_id="candidate-clarify-before-write",
        version="0.1.0-draft",
        parent_config_sha256=BASE_CONFIGURATION_SHA256,
        baseline_evidence_sha256=baseline_sha256,
        rollback_config_sha256=BASE_CONFIGURATION_SHA256,
        predicted_verified_success_gain=0.05,
        affected_capabilities=ACTUAL_CAPABILITIES,
        changes=(
            DeclarativeChange(
                "prompts.policy",
                "Check order identity and approval before ticket handoff. "
                "No refunds or order changes.",
            ),
            DeclarativeChange(
                "skill_selection.instruction",
                "Look up the requested order. Ask for clarification when approval is ambiguous.",
            ),
            DeclarativeChange(
                "context_policy.assembly_note",
                "Keep trusted policy and tool manifest before the untrusted request.",
            ),
        ),
    )


def run_study() -> dict[str, object]:
    """Create a dry-run candidate tied to the actual frozen P20 baseline."""
    baseline = workflow_study.run_study()
    baseline_sha256 = baseline["sha256"]
    if not isinstance(baseline_sha256, str):
        raise ImprovementContractError("workflow baseline has no digest")
    candidate = validate_candidate(_candidate(baseline_sha256), baseline_sha256=baseline_sha256)
    body: dict[str, object] = {
        "schema": SCHEMA,
        "mode": "dry_run",
        "base_configuration_sha256": BASE_CONFIGURATION_SHA256,
        "baseline_evidence_sha256": baseline_sha256,
        "candidate": {**candidate.data(), "sha256": candidate.sha256},
        "rollback": rollback_target(candidate),
        "execution": {"candidate_executed": False, "promotion": "NO_CHANGE"},
    }
    return {**body, "sha256": sha256_text(canonical_json(body))}


def replay_study(report: Mapping[str, object]) -> dict[str, object]:
    """Recompute the dry run and reject any altered lineage or payload."""
    if not isinstance(report, Mapping):
        raise TypeError("improvement report must be a mapping")
    received = dict(report)
    checksum = received.pop("sha256", None)
    if not isinstance(checksum, str) or checksum != sha256_text(canonical_json(received)):
        raise ValueError("improvement study checksum mismatch")
    actual = run_study()
    if canonical_json(actual) != canonical_json(report):
        raise ValueError("improvement study replay diverged")
    return actual
