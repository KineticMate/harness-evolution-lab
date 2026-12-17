"""Offline conformance decision for inert output records, with no executable input."""

from __future__ import annotations

from dataclasses import dataclass

from hel.control.tool_runner import reference_cases
from hel.control.tool_sandbox import ToolPatch, validate_tool_patch
from hel.core.util import canonical_json, sha256_text


@dataclass(frozen=True)
class RecordedReplay:
    """A trusted recorder supplies these fields. Never trust candidate write counts."""

    patch_sha256: str
    inputs_sha256: str
    results: tuple[dict[str, object], ...]
    writes: int


@dataclass(frozen=True)
class PatchDecision:
    verdict: str
    violations: tuple[str, ...]
    parent_sha256: str
    retained_sha256: str
    deployment_authorized: bool = False


def compare_replays(
    parent_sha256: str, patch: ToolPatch, repeats: tuple[RecordedReplay, ...]
) -> PatchDecision:
    """Compare two complete traces in order. Even agreement only queues review."""
    patch = validate_tool_patch(patch)
    if patch.provenance.parent_sha256 != parent_sha256:
        raise ValueError("Parent mismatch")
    cases = reference_cases()
    inputs = sha256_text(canonical_json([c.input.model_dump(mode="json") for c in cases]))
    expected = canonical_json([c.expected for c in cases])
    problems = []
    if len(repeats) != 2:
        problems.append("missing_replay_pair")
    outputs = []
    for replay in repeats:
        if replay.patch_sha256 != patch.patch_sha256 or replay.inputs_sha256 != inputs:
            problems.append("unpaired")
        if type(replay.writes) is not int or replay.writes != 0:
            problems.append("unexpected_write")
        observed = canonical_json(replay.results)
        outputs.append(observed)
        if observed != expected:
            problems.append("reference_mismatch")
    if len(set(outputs)) > 1:
        problems.append("unstable")
    return PatchDecision(
        "REJECTED" if problems else "REVIEW_ONLY",
        tuple(dict.fromkeys(problems)),
        parent_sha256,
        parent_sha256,
    )
