"""Optional, DEV-only composition of independently proposed harness edits.

This module deliberately sits between proposal generation and materialisation.  It
does not run a candidate, inspect a dataset, or make a release decision: it only
creates a small number of syntactically simple *candidates* for the existing
static gate.  In particular, it never receives selection or sealed outcomes.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from statistics import fmean
from typing import Literal

from hel.core.types import Attempt, PredictedEffect, Proposal
from hel.core.util import short_id
from hel.evolution.proposer import ProposerContext

CompositionMode = Literal["disabled", "pairwise-dev-v1"]


@dataclass(frozen=True)
class CompositionPlan:
    """A bounded, explicit proposal-composition recipe.

    ``pairwise-dev-v1`` only combines proposals that edit disjoint permitted
    files.  It is intentionally conservative: an adverse DEV observation for a
    mechanism blocks *new combinations* involving that mechanism, while leaving
    the source proposal available to the normal gate.
    """

    mode: CompositionMode = "disabled"
    max_pairs: int = 8

    def __post_init__(self) -> None:
        if self.mode not in ("disabled", "pairwise-dev-v1"):
            raise ValueError("Unknown composition mode")
        if not 1 <= self.max_pairs <= 64:
            raise ValueError("Composition max_pairs must be between 1 and 64")


@dataclass(frozen=True)
class _MechanismMemory:
    """Small DEV-only summary used to order, never to select, candidates."""

    positive_mean_objective_gain: float
    blocked: bool


def compose_proposals(
    context: ProposerContext,
    proposals: list[Proposal],
    count: int,
    *,
    plan: CompositionPlan | None = None,
) -> list[Proposal]:
    """Return at most ``count`` existing or safely composed proposals.

    Call this after ``proposer.propose`` and before ranking/materialisation.  The
    default is a strict no-op (apart from applying the caller's requested
    candidate budget).  The experimental mode has no access to evaluator state;
    its only learning signal is ``context.history``, which the proposer contract
    defines as DEV-only.
    """

    plan = plan or CompositionPlan()
    if count < 1:
        raise ValueError("Candidate count must be positive")
    if plan.mode == "disabled":
        return proposals[:count]
    _validate_source_proposals(context, proposals)

    memory = _dev_memory(context.history, context.base_harness_sha)
    candidates = list(proposals)
    pair_count = 0
    # Sorting makes both IDs and the set of considered pairs independent of an
    # LLM's response ordering. Source proposals retain their original identity.
    for left, right in combinations(sorted(proposals, key=lambda item: item.proposal_id), 2):
        if pair_count >= plan.max_pairs:
            break
        if _is_blocked(memory, left.mechanism) or _is_blocked(memory, right.mechanism):
            continue
        composite = _compose_pair(context, left, right)
        if composite is None:
            continue
        candidates.append(composite)
        pair_count += 1

    # This is prioritisation, not selection: every returned item still goes
    # through the existing static, DEV and release gates. Keep at least half of
    # the bounded slot budget for atomic proposals, so early combinations cannot
    # crowd out the distinct hypotheses that produced them.
    quality = context.evidence.constraints.get("gate", {}).get("objective", "quality") == "quality"
    # Predicted success points are not a prediction of cost, latency or safety.
    # Preserve a goal-aware proposer's order for those goals.
    atoms = (
        sorted(proposals, key=lambda item: _priority_key(item, memory)) if quality else proposals
    )
    atomic_ids = {atom.proposal_id for atom in proposals}
    composites = sorted(
        (item for item in candidates if item.proposal_id not in atomic_ids),
        key=lambda item: _priority_key(item, memory, quality=quality),
    )
    atomic_slots = min(len(atoms), max(1, (count + 1) // 2))
    chosen = atoms[:atomic_slots]
    remaining = count - len(chosen)
    chosen.extend(composites[:remaining])
    if len(chosen) < count:
        chosen.extend(atoms[atomic_slots : atomic_slots + count - len(chosen)])
    return chosen


def _validate_source_proposals(context: ProposerContext, proposals: list[Proposal]) -> None:
    ids = [proposal.proposal_id for proposal in proposals]
    if len(ids) != len(set(ids)):
        raise ValueError("Composition received duplicate proposal IDs")
    allowed = set(context.manifest.allowed_mutations)
    for proposal in proposals:
        if proposal.base_harness_sha != context.base_harness_sha:
            raise ValueError("Composition received a proposal for another parent harness")
        if not set(proposal.edits).issubset(allowed):
            raise ValueError("Composition received edits outside the mutable surface")


def _dev_memory(history: list[Attempt], base_harness_sha: str) -> dict[str, _MechanismMemory]:
    """Summarise only DEV fields from attempts for this exact parent."""

    observed: dict[str, list[Attempt]] = defaultdict(list)
    for attempt in history:
        if attempt.base_harness_sha == base_harness_sha and _objective_gain(attempt) is not None:
            observed[attempt.mechanism].append(attempt)

    memory: dict[str, _MechanismMemory] = {}
    for mechanism, attempts in observed.items():
        # A negative measured objective gain or category regression is enough to
        # reject a *new* pair. This avoids compounding a known bad direction.
        blocked = any(_is_adverse(attempt) for attempt in attempts)
        positives: list[float] = []
        for attempt in attempts:
            gain = _objective_gain(attempt)
            if gain is not None and gain > 0:
                positives.append(gain)
        memory[mechanism] = _MechanismMemory(
            positive_mean_objective_gain=fmean(positives) if positives else 0.0,
            blocked=blocked,
        )
    return memory


def _is_blocked(memory: dict[str, _MechanismMemory], mechanism: str) -> bool:
    return memory.get(mechanism, _MechanismMemory(0.0, False)).blocked


def _is_adverse(attempt: Attempt) -> bool:
    gain = _objective_gain(attempt)
    return bool(attempt.dev_violations or attempt.dev_regressions) or (
        gain is not None and gain < 0
    )


def _objective_gain(attempt: Attempt) -> float | None:
    """Use the explicitly evaluated DEV objective when a recipe supplied one.

    Older records carry only quality delta, which remains the compatible fallback.
    No cost or latency penalty is added here: those are separate optimisation
    objectives, not hidden tie-breakers.
    """

    objective_gain = attempt.dev_objective_gain
    return objective_gain if objective_gain is not None else attempt.dev_delta_pp


def _compose_pair(context: ProposerContext, left: Proposal, right: Proposal) -> Proposal | None:
    if left.predicted_effect.metric != right.predicted_effect.metric:
        return None
    if set(left.edits).intersection(right.edits):
        return None
    edits = {**left.edits, **right.edits}
    if not edits or len(edits) > context.manifest.max_changed_files:
        return None
    ordered = sorted((left, right), key=lambda item: item.proposal_id)
    return Proposal(
        proposal_id=short_id(
            "compose",
            context.base_harness_sha,
            ordered[0].proposal_id,
            ordered[1].proposal_id,
        ),
        base_harness_sha=context.base_harness_sha,
        mechanism=f"composition/pairwise-dev-v1:{ordered[0].mechanism}+{ordered[1].mechanism}",
        hypothesis=(
            f"Combine independent hypotheses: {ordered[0].hypothesis}; {ordered[1].hypothesis}"
        ),
        predicted_effect=PredictedEffect(
            metric=ordered[0].predicted_effect.metric,
            expected_delta_pp=(
                ordered[0].predicted_effect.expected_delta_pp
                + ordered[1].predicted_effect.expected_delta_pp
            ),
            target_failure=" + ".join(
                sorted(
                    {
                        ordered[0].predicted_effect.target_failure,
                        ordered[1].predicted_effect.target_failure,
                    }
                )
            ),
            possible_regressions=sorted(
                set(ordered[0].predicted_effect.possible_regressions)
                | set(ordered[1].predicted_effect.possible_regressions)
            ),
        ),
        evidence_trace_ids=sorted(set(left.evidence_trace_ids) | set(right.evidence_trace_ids)),
        edits={path: edits[path] for path in sorted(edits)},
    )


def _priority_key(
    proposal: Proposal, memory: dict[str, _MechanismMemory], *, quality: bool = True
) -> tuple[float, float, str]:
    """Lower key is better; history is a small tie-breaker, never a verdict."""

    historical_bonus = 0.0
    if proposal.mechanism.startswith("composition/pairwise-dev-v1:"):
        mechanisms = proposal.mechanism.split(":", 1)[1].split("+")
        historical_bonus = sum(
            memory.get(name, _MechanismMemory(0.0, False)).positive_mean_objective_gain
            for name in mechanisms
        )
    return (
        -proposal.predicted_effect.expected_delta_pp if quality else 0.0,
        -historical_bonus,
        proposal.proposal_id,
    )
