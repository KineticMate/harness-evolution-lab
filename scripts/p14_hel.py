"""HEL P14.2 adapter, limited to the preregistered public dry-run stages."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from hel.core.harness import load_harness
from hel.core.types import PredictedEffect, Proposal
from hel.evolution.operators import OperatorPlan, rank_proposals, select_parent

StageEvaluator = Callable[[str], dict[str, bool]]
_OPERATOR = "policies/constraints.yaml:negation_handling:off->filter"


def _recipe_candidate(root: Path) -> dict[str, Any]:
    """Resolve HEL's local controller over the externally staged candidate.

    The adapter intentionally receives neither gold labels nor any task outcome.
    It only selects the incumbent and ranks the one already-approved proposal.
    """
    incumbent = load_harness(root / "harness")
    staged = load_harness(root / "candidate")
    plan = OperatorPlan(parent="incumbent-v1", rank="source", stop="one-round")
    parent = select_parent(plan, incumbent)
    if parent.parent is None:
        raise ValueError("P14 parent selector abstained")
    proposal = Proposal(
        proposal_id=f"p14-{staged.sha[:16]}",
        base_harness_sha=incumbent.sha,
        mechanism="constraint-filter",
        hypothesis="Fixed preregistered constraint-policy mutation.",
        predicted_effect=PredictedEffect(
            expected_delta_pp=0.0,
            target_failure="declared-operator",
            possible_regressions=[],
        ),
        evidence_trace_ids=[],
        edits={"policies/constraints.yaml": staged.read("policies/constraints.yaml")},
    )
    ranked = rank_proposals(plan, [proposal])
    if ranked != [proposal]:
        raise ValueError("P14 rank operator did not retain the fixed candidate")
    return {
        "parent": parent.reason,
        "operator_plan": plan.describe(),
        "ranked_candidates": len(ranked),
        "candidate_harness_sha": staged.sha,
    }


def run(seed: int, task_ids: list[str], evaluate: StageEvaluator) -> dict[str, Any]:
    """Request two complete common-evaluator blocks in the frozen order.

    The seed is a receipt field.  The fixed P14.2 operator is deterministic, so
    it does not alter the declared baseline/candidate sequence.
    """
    if type(seed) is not int or seed < 0:
        raise ValueError("P14 seed must be a non-negative integer")
    if not task_ids or len(task_ids) != len(set(task_ids)) or any(not item for item in task_ids):
        raise ValueError("P14 requires one unique nonempty task ID per input")
    controller = _recipe_candidate(Path.cwd())
    observations: dict[str, dict[str, bool]] = {}
    for stage in ("baseline", "candidate"):
        verdicts = evaluate(stage)
        invalid = set(verdicts) != set(task_ids) or any(
            type(value) is not bool for value in verdicts.values()
        )
        if invalid:
            raise ValueError("P14 evaluator returned unmatched structural receipts")
        observations[stage] = dict(verdicts)
    return {
        "engine": "hel",
        "seed": seed,
        "stages": ("baseline", "candidate"),
        "task_count": len(task_ids),
        "complete_blocks": 2,
        "operator": _OPERATOR,
        "controller": controller,
        # Signal bits stay with the evaluator.  This adapter exposes only
        # exposure receipts, never scores, labels, or a quality judgement.
        "receipt_counts": {stage: sum(values.values()) for stage, values in observations.items()},
    }
