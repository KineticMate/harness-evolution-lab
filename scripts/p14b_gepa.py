"""Offline P14.2b driver for the pinned upstream GEAR GEPA search loop.

The host provides a small ``lab`` object.  It owns candidate materialisation,
the public DEV executor and scoring.  This module owns only GEAR's genuine
search-state transitions, evidence cache and proposal planning.
"""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from importlib import import_module
from typing import Any, Protocol


class Lab(Protocol):
    """The deliberately narrow P14.2b execution boundary."""

    families: dict[str, str]
    categories: dict[str, str]
    base: str
    base_sha: str

    def options(self, parent_id: str) -> dict[str, Any]: ...

    def create(self, generation: int, parent_id: str, candidate_id: str, action: str) -> str: ...

    def scores(self, candidate_id: str, task_ids: tuple[str, ...]) -> dict[str, int]: ...

    def finish(self, generation: int, incumbent_id: str) -> None: ...


_ACTIONS = {
    "negative_constraint": ("constraint-filter",),
    "vocabulary": ("mined-expansions", "description-weight"),
    "broad_intent": ("generic-cue-routing", "broad-default-routing"),
    "multi_variant": ("generic-cue-routing",),
    "exact_product": ("description-weight",),
}


def _imports() -> dict[str, Any]:
    """Load exactly the staged upstream package, supplied by the P14.2b runner."""
    contracts = import_module("gear.search.contracts_v1")
    return {
        "GEPA": import_module("gear.algorithms.gepa").GEPA,
        "AlgorithmState": contracts.AlgorithmState,
        "Budget": contracts.Budget,
        "Candidate": contracts.Candidate,
        "Evidence": contracts.Evidence,
        "OperationResult": contracts.OperationResult,
        "ProposalPlan": contracts.ProposalPlan,
        "RankingInput": contracts.RankingInput,
        "SearchView": contracts.SearchView,
        "Task": contracts.Task,
        "rank_candidates": import_module("gear.search.ranking").rank_candidates,
        "select_parent": import_module("gear.search.parents").select_parent,
    }


def _generation(candidate_id: str) -> int:
    """Convert upstream r0-b0-candidate-0 IDs into human generation numbers."""
    try:
        return int(candidate_id.split("-", 1)[0][1:]) + 1
    except (IndexError, ValueError) as error:
        raise ValueError(f"unexpected GEAR candidate ID {candidate_id!r}") from error


def run(seed: int, lab: Lab, *, first_slate=None, slate=None) -> dict[str, Any]:
    """Run five GEAR generations with three legal proposals each.

    Scores are requested only for the exact task scope emitted by GEPA.  The
    host cannot inject candidate quality into the planner, and this driver
    cannot inspect gold labels or catalog contents.
    """
    if type(seed) is not int or seed < 0:
        raise ValueError("P14.2b seed must be a non-negative integer")
    if not lab.families or set(lab.families) != set(lab.categories):
        raise ValueError("P14.2b needs a category and family for every public task")
    if not isinstance(lab.base, str) or not lab.base:
        raise ValueError("P14.2b needs a base candidate")

    upstream = _imports()
    task_ids = tuple(sorted(lab.families))
    task_lookup = {
        task_id: upstream["Task"](task_id, lab.families[task_id]) for task_id in task_ids
    }
    candidate_actions: dict[str, str] = {lab.base: "baseline"}
    candidate_shas: dict[str, str] = {lab.base: lab.base_sha}
    generations: list[dict[str, Any]] = []

    def planner(view: Any) -> Any:
        failures = tuple(cell.task_id for cell in view.failures if cell.score == 0)
        by_category: dict[str, int] = {}
        for task_id in failures:
            category = lab.categories[task_id]
            by_category[category] = by_category.get(category, 0) + 1
        preferred = [
            action
            for category, _ in sorted(by_category.items(), key=lambda item: (-item[1], item[0]))
            for action in _ACTIONS.get(category, ())
        ]
        legal = lab.options(view.parent.candidate_id)
        actions = list(dict.fromkeys(action for action in preferred if action in legal))
        # ``lab.options`` removes configurations already tested in this arm.
        # Keep the engine independent of how equivalence is represented there.
        if len(actions) < view.candidate_limit:
            remaining = sorted(
                (action for action in legal if action not in actions),
                key=lambda action: sha256(
                    f"{seed}|{view.parent.candidate_id}|{action}".encode()
                ).hexdigest(),
            )
            actions.extend(remaining)
        actions = actions[: view.candidate_limit]
        if slate is not None:
            actions = slate(1 + (len(candidate_actions) - 1) // 3, actions, legal)
        elif first_slate is not None and len(candidate_actions) == 1:
            actions = first_slate(actions, legal)
        if len(actions) != view.candidate_limit:
            raise ValueError("GEAR lacks three legal P14.2b actions for this parent")
        return upstream["ProposalPlan"](
            tuple(actions), tuple(sorted(set(failures))), "category-weighted legal actions"
        )

    def parent_policy(parent_input: Any, rng: Any) -> Any:
        """Keep only parents that can make a legal, failure-driven proposal."""
        eligible = tuple(
            option
            for option in parent_input.eligible
            if lab.options(option.candidate_id)
            and any(score < 1 for _, score in option.task_scores)
        )
        if not eligible:
            # The upstream policy still owns abstention and deterministic choice.
            eligible = parent_input.eligible
        narrowed = replace(parent_input, eligible=eligible)
        return upstream["select_parent"](narrowed, rng)

    algorithm = upstream["GEPA"](proposal_planner=planner, parent_policy=parent_policy)
    view = upstream["SearchView"](
        run_id=f"p14b-gear-{seed}",
        step_id=0,
        seed=str(seed),
        tasks=tuple(task_lookup.values()),
        candidates=(upstream["Candidate"](lab.base, lab.base_sha),),
        evidence=(),
        completed=(),
        budget=upstream["Budget"](
            evaluations_remaining=16 * len(task_ids),
            candidates_remaining=15,
            rounds=5,
            repetitions=1,
            generation_requests_remaining=5,
            generation_batch_capacity=3,
        ),
        anchor_id=lab.base,
        objective=None,
    )
    state = upstream["AlgorithmState"]()
    finished: set[int] = set()
    operations: list[dict[str, Any]] = []

    def record_generation(generation: int) -> None:
        if generation in finished:
            return
        complete = upstream["rank_candidates"](
            # GEPA's native ranker accepts only fully observed global profiles.
            upstream["RankingInput"](
                tuple(candidate.id for candidate in view.candidates),
                task_ids,
                view.evidence,
                1,
                anchor_id=lab.base,
            )
        )
        incumbent = next(iter(complete.candidate_ids), lab.base)
        lab.finish(generation, incumbent)
        generations.append(
            {
                "generation": generation,
                "incumbent_id": incumbent,
                "incumbent_sha": candidate_shas[incumbent],
                "global_score": dict(complete.scores).get(incumbent),
                "created": [
                    {"candidate_id": candidate, "action": candidate_actions[candidate]}
                    for candidate in candidate_actions
                    if candidate != lab.base and _generation(candidate) == generation
                ],
            }
        )
        finished.add(generation)

    for _step in range(1000):
        previous_round = int(state.data.get("round", 0))
        decision = algorithm.step(view, state)
        state = decision.state
        if not decision.operations:
            raise RuntimeError("GEPA made no progress")
        terminal = False
        for index, operation in enumerate(decision.operations):
            result = upstream["OperationResult"](
                f"{view.step_id}:{index}", operation.kind, "complete", operation.candidate_id
            )
            if operation.kind == "generate_candidate":
                if not operation.candidate_id or not operation.parent_id:
                    raise ValueError("GEPA generation lacks candidate lineage")
                action = str((operation.payload or {}).get("hypothesis", ""))
                if action not in lab.options(operation.parent_id):
                    raise ValueError("GEPA requested an action outside the legal DSL")
                sha = lab.create(
                    _generation(operation.candidate_id),
                    operation.parent_id,
                    operation.candidate_id,
                    action,
                )
                candidate_actions[operation.candidate_id] = action
                candidate_shas[operation.candidate_id] = sha
                view = replace(
                    view,
                    candidates=view.candidates
                    + (upstream["Candidate"](operation.candidate_id, sha, operation.parent_id),),
                    budget=replace(
                        view.budget, candidates_remaining=view.budget.candidates_remaining - 1
                    ),
                )
            elif operation.kind == "evaluate_seed":
                if not operation.candidate_id or set(operation.task_ids) - set(task_ids):
                    raise ValueError("GEPA requested an invalid public task scope")
                outcomes = lab.scores(operation.candidate_id, operation.task_ids)
                if set(outcomes) != set(operation.task_ids) or any(
                    value not in (0, 1) for value in outcomes.values()
                ):
                    raise ValueError("P14.2b scorer returned invalid binary outcomes")
                existing = {(cell.candidate_id, cell.task_id) for cell in view.evidence}
                evidence = list(view.evidence)
                for task_id in operation.task_ids:
                    if (operation.candidate_id, task_id) not in existing:
                        evidence.append(
                            upstream["Evidence"](
                                operation.candidate_id,
                                task_id,
                                0,
                                float(outcomes[task_id]),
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
                        - sum(
                            (operation.candidate_id, task_id) not in existing
                            for task_id in operation.task_ids
                        ),
                    ),
                )
            elif operation.kind == "diagnose_seed":
                # The planner derives its evidence entirely from cached binary
                # scores and public category IDs.  No labels enter GEAR itself.
                result = replace(result, data={"source": "binary cached evidence"})
            elif operation.kind in ("nominate", "stop"):
                terminal = True
            else:
                raise ValueError(f"unexpected GEPA operation {operation.kind}")
            operations.append(
                {
                    "step": view.step_id,
                    "kind": operation.kind,
                    "candidate_id": operation.candidate_id,
                    "parent_id": operation.parent_id,
                    "scope": operation.scope,
                    "task_count": len(operation.task_ids),
                }
            )
            view = replace(view, completed=view.completed + (result,))
        view = replace(view, step_id=view.step_id + 1)
        next_round = int(state.data.get("round", previous_round))
        if next_round > previous_round:
            record_generation(previous_round + 1)
        if terminal:
            break
    else:
        raise RuntimeError("GEPA exceeded the P14.2b step limit")

    # GEPA's fifth round finishes with nominate/stop, without a sixth-round
    # transition.  Every generation must have a globally observed incumbent.
    for generation in range(1, 6):
        record_generation(generation)
    if len([item for item in candidate_actions if item != lab.base]) != 15:
        raise ValueError("GEPA did not create exactly fifteen candidates")
    return {
        "engine": "gear-gepa",
        "seed": seed,
        "generations": sorted(generations, key=lambda item: item["generation"]),
        "candidate_actions": candidate_actions,
        "candidate_shas": candidate_shas,
        "operations": operations,
        "evaluations_used": 16 * len(task_ids) - view.budget.evaluations_remaining,
    }
