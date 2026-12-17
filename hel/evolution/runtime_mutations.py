"""Finite DEV search. The generator only sees validated parent configurations."""

from __future__ import annotations

from dataclasses import dataclass

from hel.runtime.operations.improvement import (
    ACTUAL_CAPABILITIES,
    ALLOWED_REPLACEMENTS,
    BASE_CONFIGURATION_SHA256,
    DeclarativeChange,
    ImprovementCandidate,
    validate_candidate,
)

Genome = tuple[str, ...]
DRAFT: Genome = tuple(
    sorted(("prompts.policy", "skill_selection.instruction", "context_policy.assembly_note"))
)


@dataclass(frozen=True)
class Mutation:
    paths: Genome
    parents: tuple[Genome, ...]
    candidate: ImprovementCandidate


def expand(parents: list[Genome], generation: int, baseline_sha256: str) -> list[Mutation]:
    """Grow the surviving beam by one field, deduplicating convergent children."""
    children: dict[Genome, list[Genome]] = {}
    for parent in parents:
        if len(parent) != generation - 1 or set(parent) - ALLOWED_REPLACEMENTS.keys():
            raise ValueError("invalid DEV parent")
        for path in sorted(ALLOWED_REPLACEMENTS.keys() - set(parent)):
            child = tuple(sorted((*parent, path)))
            children.setdefault(child, []).append(parent)
    # The previously registered draft is an external seed at the same edit depth.
    if generation == len(DRAFT):
        children.setdefault(DRAFT, [])
    result = []
    for i, paths in enumerate(sorted(children), 1):
        draft = paths == DRAFT
        candidate = ImprovementCandidate(
            candidate_id="candidate-clarify-before-write"
            if draft
            else f"candidate-g{generation}-{i}",
            version="0.1.0-draft" if draft else f"0.{generation}.{i}-draft",
            parent_config_sha256=BASE_CONFIGURATION_SHA256,
            rollback_config_sha256=BASE_CONFIGURATION_SHA256,
            baseline_evidence_sha256=baseline_sha256,
            predicted_verified_success_gain=0.05,
            affected_capabilities=ACTUAL_CAPABILITIES,
            changes=tuple(
                DeclarativeChange(p, sorted(ALLOWED_REPLACEMENTS[p])[0])
                for p in (
                    (
                        "prompts.policy",
                        "skill_selection.instruction",
                        "context_policy.assembly_note",
                    )
                    if draft
                    else paths
                )
            ),
        )
        result.append(
            Mutation(
                paths,
                tuple(children[paths]),
                validate_candidate(candidate, baseline_sha256=baseline_sha256),
            )
        )
    return result
