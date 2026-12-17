"""P14.2 adapter for one bounded run of the pinned upstream GEAR workflow.

This module deliberately does not know task queries, relevance labels, catalog
contents, or ranking contents.  ``evaluate`` is a process-boundary callback:
it receives only the stage name and returns one structural receipt per task.
Those receipts are recorded for completeness, but are never supplied to GEAR
as optimisation feedback.  The upstream search receives a constant neutral
signal solely to drive its real, finite ``RandomSearch`` state machine.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

GEAR_REVISION = "8759626a91fbaf8955696489fff9e57427032d6a"
_NEUTRAL_SIGNAL = 0.5
_MAX_STEPS = 20

Evaluate = Callable[[str], dict[str, bool]]


def _load_upstream() -> dict[str, Any]:
    """Import the package staged and revision-checked by the P14.2 controller."""
    from gear import canonical
    from gear.algorithms import RandomSearch
    from gear.search import contracts_v1 as contracts

    return {
        "RandomSearch": RandomSearch,
        "digest": canonical.digest,
        "AlgorithmState": contracts.AlgorithmState,
        "Budget": contracts.Budget,
        "Candidate": contracts.Candidate,
        "Evidence": contracts.Evidence,
        "OperationResult": contracts.OperationResult,
        "SearchView": contracts.SearchView,
        "Task": contracts.Task,
    }


def _validated_receipt(
    stage: str, task_ids: tuple[str, ...], evaluate: Evaluate
) -> dict[str, bool]:
    receipt = evaluate(stage)
    if not isinstance(receipt, dict) or set(receipt) != set(task_ids):
        raise ValueError(f"{stage} receipt must contain every task exactly once")
    if any(type(value) is not bool for value in receipt.values()):
        raise ValueError(f"{stage} receipt values must be bool")
    return receipt


def run(seed: int, task_ids: list[str], evaluate: Evaluate) -> dict[str, Any]:
    """Run one baseline and one candidate through upstream ``RandomSearch``.

    The callback is called exactly twice and in this order: ``baseline``, then
    ``candidate``.  It owns materialising the pre-authorised edit, executing
    each task and scoring its own structural ``completed`` receipt.  GEAR
    gets neither that receipt nor any benchmark score, label, query or result.
    """
    if type(seed) is not int:
        raise TypeError("seed must be an int")
    ids = tuple(task_ids)
    if not ids or any(not isinstance(task_id, str) or not task_id for task_id in ids):
        raise ValueError("task_ids must be non-empty strings")
    if len(set(ids)) != len(ids):
        raise ValueError("task_ids must be unique")

    upstream = _load_upstream()
    # Family is only an internal, deterministic partition.  RandomSearch here
    # has one global stage, so it cannot change task exposure.
    tasks = tuple(upstream["Task"](task_id, task_id.rsplit(".", 1)[0]) for task_id in ids)
    anchor = "p14-anchor"
    view = upstream["SearchView"](
        run_id=f"p14-gear-{seed}",
        step_id=0,
        seed=str(seed),
        tasks=tasks,
        candidates=(upstream["Candidate"](anchor, upstream["digest"]("p14-baseline")),),
        evidence=(),
        completed=(),
        budget=upstream["Budget"](
            evaluations_remaining=2 * len(ids),
            candidates_remaining=1,
            rounds=1,
            repetitions=1,
            generation_requests_remaining=1,
            generation_batch_capacity=1,
        ),
        anchor_id=anchor,
        objective=None,
    )
    algorithm = upstream["RandomSearch"](diagnose=False)
    state = upstream["AlgorithmState"]()
    callback_order: list[str] = []
    receipt_summary: dict[str, int] = {}
    operations: list[str] = []

    for _ in range(_MAX_STEPS):
        decision = algorithm.step(view, state)
        state = decision.state
        if not decision.operations:
            raise RuntimeError("upstream GEAR made no progress")
        terminal = False
        for operation_index, operation in enumerate(decision.operations):
            operations.append(operation.kind)
            result = upstream["OperationResult"](
                f"{view.step_id}:{operation_index}",
                operation.kind,
                "complete",
                operation.candidate_id,
            )
            if operation.kind == "generate_candidate":
                if operation.candidate_id is None or operation.parent_id != anchor:
                    raise RuntimeError("GEAR proposed an unexpected candidate")
                view = replace(
                    view,
                    candidates=view.candidates
                    + (
                        upstream["Candidate"](
                            operation.candidate_id,
                            upstream["digest"]("p14-negation-handling-off-to-filter"),
                            operation.parent_id,
                        ),
                    ),
                    budget=replace(
                        view.budget,
                        candidates_remaining=view.budget.candidates_remaining - 1,
                    ),
                )
            elif operation.kind == "evaluate_seed":
                if set(operation.task_ids) != set(ids) or len(operation.task_ids) != len(ids):
                    raise RuntimeError("GEAR requested incomplete or unequal task exposure")
                stage = "baseline" if operation.candidate_id == anchor else "candidate"
                if stage in callback_order:
                    # The upstream engine may request cached anchor evidence
                    # alongside a candidate.  Never execute a block twice.
                    if all(
                        any(
                            cell.candidate_id == operation.candidate_id and cell.task_id == task_id
                            for cell in view.evidence
                        )
                        for task_id in operation.task_ids
                    ):
                        view = replace(view, completed=view.completed + (result,))
                        continue
                    raise RuntimeError(f"GEAR requested a duplicate {stage} block")
                expected_stage = "baseline" if not callback_order else "candidate"
                if stage != expected_stage:
                    raise RuntimeError("GEAR did not preserve baseline then candidate order")
                receipt = _validated_receipt(stage, ids, evaluate)
                callback_order.append(stage)
                receipt_summary[stage] = sum(receipt.values())
                evidence = list(view.evidence)
                for task_id in operation.task_ids:
                    evidence.append(
                        upstream["Evidence"](
                            operation.candidate_id,
                            task_id,
                            0,
                            _NEUTRAL_SIGNAL,
                            "valid",
                            operation.scope,
                        )
                    )
                view = replace(
                    view,
                    evidence=tuple(evidence),
                    budget=replace(
                        view.budget,
                        evaluations_remaining=view.budget.evaluations_remaining
                        - len(operation.task_ids),
                    ),
                )
            elif operation.kind in ("nominate", "stop"):
                terminal = True
            elif operation.kind == "diagnose_seed":
                raise RuntimeError("P14.2 GEAR adapter disables diagnosis")
            view = replace(view, completed=view.completed + (result,))
        if terminal:
            break
        view = replace(view, step_id=view.step_id + 1)
    else:
        raise RuntimeError("upstream GEAR did not terminate within the P14.2 bound")

    if callback_order != ["baseline", "candidate"]:
        raise RuntimeError("P14.2 requires exactly one complete baseline and candidate block")
    return {
        "engine": "gear-random-search",
        "upstream_revision": GEAR_REVISION,
        "seed": seed,
        "task_count": len(ids),
        "callback_order": callback_order,
        "receipt_counts": receipt_summary,
        "neutral_signal": _NEUTRAL_SIGNAL,
        "operation_kinds": operations,
        "candidate_blocks": 1,
        "baseline_blocks": 1,
    }
