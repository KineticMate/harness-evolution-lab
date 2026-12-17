"""Review-only DEV regression candidates generated from recorded failures."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hel.core.types import Check, Perturbation, Task, WorldSpec
from hel.core.util import canonical_json, sha256_text, write_json


class RegressionError(ValueError):
    pass


@dataclass(frozen=True)
class RegressionCandidate:
    task: Task
    source_run_id: str
    source_family_id: str
    source_checkpoint_count: int
    variation: str

    def model_dump(self) -> dict[str, Any]:
        return {
            "task": self.task.model_dump(),
            "source_run_id": self.source_run_id,
            "source_family_id": self.source_family_id,
            "source_checkpoint_count": self.source_checkpoint_count,
            "variation": self.variation,
        }


def _normalise_query(query: str) -> str:
    return re.sub(r"\d{4,6}", "<order>", " ".join(query.lower().split()))


def _refunded_payment(task: Task) -> str:
    for check in task.checks:
        args = check.args
        if (
            check.check == "field_equals"
            and args.get("table") == "payments"
            and args.get("field") == "status"
            and args.get("value") == "refunded"
        ):
            return str(args["id"])
    raise RegressionError("source scenario has no expected refund to vary")


def _task(
    source: Task, variation: str, world: WorldSpec, checks: list[Check] | None = None
) -> Task:
    digest = sha256_text(
        canonical_json({"source": source.id, "variation": variation, "world": world.model_dump()})
    )
    return source.model_copy(
        update={
            "id": f"orders_v3_generated_{digest[:12]}",
            "family_id": f"generated_{source.family_id}_{variation}",
            "query": source.query,
            "world": world,
            "checks": checks if checks is not None else source.checks,
        }
    )


def derive(
    source: Task, *, source_run_id: str, source_checkpoint_count: int
) -> list[RegressionCandidate]:
    """Make four deterministic fault variants from one DEV refund scenario."""
    if source.split != "dev":
        raise RegressionError("regression scenarios may only be derived from DEV tasks")
    if source.world is None:
        raise RegressionError("regression scenarios require a stateful source task")
    source_world = source.world
    if source_checkpoint_count < 1:
        raise RegressionError("a recorded source checkpoint is required")
    payment_id = _refunded_payment(source)
    if payment_id not in source_world.state.get("payments", {}):
        raise RegressionError("expected refund payment is absent from the source world")

    def make_world(
        perturbations: list[Perturbation], state: dict[str, Any] | None = None
    ) -> WorldSpec:
        return WorldSpec(
            seed=source_world.seed,
            state=copy.deepcopy(state if state is not None else source_world.state),
            perturbations=[*source_world.perturbations, *perturbations],
        )

    retry = make_world([Perturbation(tool="list_payments", kind="error", times=1)])
    stale = make_world([Perturbation(tool="get_order", kind="stale_read", stale={"amount": 0})])
    concurrent = make_world(
        [
            Perturbation(
                tool="list_payments",
                kind="concurrent_write",
                table="payments",
                id=payment_id,
                set={"status": "refunded"},
            )
        ]
    )
    partial_state = copy.deepcopy(source_world.state)
    partial_state["payments"][payment_id]["status"] = "refunded"
    extra_id = f"partial_{payment_id}"
    extra = {
        **partial_state["payments"][payment_id],
        "status": "captured",
        "created_at": "2099-01-01T00:00:00Z",
    }
    partial_state["payments"][extra_id] = extra
    partial = make_world([], partial_state)
    variants = [
        ("retry", retry),
        ("stale_read", stale),
        ("concurrent_write", concurrent),
        ("partial_refund", partial),
    ]
    candidates = [
        RegressionCandidate(
            _task(source, name, candidate_world),
            source_run_id,
            source.family_id,
            source_checkpoint_count,
            name,
        )
        for name, candidate_world in variants
        if name != "partial_refund"
    ]
    partial_checks = list(source.checks)
    partial_checks.append(
        Check(
            check="field_equals",
            args={"table": "payments", "id": extra_id, "field": "status", "value": "refunded"},
        )
    )
    for index, check in enumerate(partial_checks):
        if check.check == "only_changed":
            records = [*check.args.get("records", []), ["payments", extra_id]]
            partial_checks[index] = Check(
                check="only_changed", args={**check.args, "records": records}
            )
    candidates.append(
        RegressionCandidate(
            _task(source, "partial_refund", partial, partial_checks),
            source_run_id,
            source.family_id,
            source_checkpoint_count,
            "partial_refund",
        )
    )
    return candidates


def deduplicate(
    candidates: list[RegressionCandidate],
) -> tuple[list[RegressionCandidate], list[str]]:
    """Keep the first candidate for a source-family/variation/query triple."""
    unique: list[RegressionCandidate] = []
    rejected: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for candidate in candidates:
        key = (
            candidate.source_family_id,
            candidate.variation,
            _normalise_query(candidate.task.query),
        )
        if key in seen:
            rejected.append(candidate.task.id)
            continue
        seen.add(key)
        unique.append(candidate)
    return unique, rejected


def assert_not_in_evaluation(
    candidates: list[RegressionCandidate], splits: dict[str, list[Task]]
) -> None:
    existing_ids = {task.id for rows in splits.values() for task in rows}
    existing_families = {task.family_id for rows in splits.values() for task in rows}
    for candidate in candidates:
        if candidate.task.id in existing_ids or candidate.task.family_id in existing_families:
            raise RegressionError("generated candidate collides with an evaluation task or family")
        if candidate.task.split != "dev" or not candidate.task.family_id.startswith("generated_"):
            raise RegressionError("generated candidate escaped the review-only DEV namespace")


def write_review_bundle(
    destination: Path, candidates: list[RegressionCandidate], rejected_ids: list[str]
) -> None:
    """Write a blocked review bundle, never a benchmark split."""
    destination.mkdir(parents=True, exist_ok=True)
    write_json(
        destination / "candidates.json",
        {
            "candidates": [candidate.model_dump() for candidate in candidates],
            "deduplicated": rejected_ids,
        },
    )
    (destination / "REVIEW.md").write_text(
        "# Orders regression candidates\n\n"
        "Status: **requires independent human review before benchmark promotion**.\n\n"
        "These DEV-derived tasks are review artifacts. They are not a dataset split and must not "
        "be evaluated as SELECTION or SEALED evidence.\n"
    )
