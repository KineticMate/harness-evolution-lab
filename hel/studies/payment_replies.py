"""Read-only secondary evaluation of the frozen orders-pl-new study.

Keep SELECTION observations out of evolution and out of the historical scores.
Only export task ordinals, fixed labels, reason codes and aggregate counts.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from hel.core.types import ReplayCapsule, RunRecord, Task
from hel.core.util import canonical_json, read_json, sha256_text
from hel.evaluation.payment_reply import VERSION, evaluate_payment_reply
from hel.evaluation.scorers import score_world

# Pin the entire canonical plan (world specs, arm SHAs, queries, checks and versions).
PLAN_SHA = "a86df8829a1dd102e232190d171f3ec5d8e6ada395e145e877c202b25587cf53"


def _checked_row(
    store: Path, arm_sha: str, task: Task, row: dict[str, Any], seen: set[str]
) -> dict[str, Any]:
    rid = row["run"]
    if not isinstance(rid, str) or not re.fullmatch(r"run_[a-f0-9]{12}", rid) or rid in seen:
        raise ValueError("Invalid or duplicate run")
    seen.add(rid)
    directory = store / "runs" / rid
    run = RunRecord.model_validate(read_json(directory / "run.json"))
    cap = ReplayCapsule.model_validate(read_json(directory / "capsule.json"))
    if not (
        cap.run_id == run.run_id == rid
        and cap.trace_id == run.trace_id
        and cap.fixture_id == "orders-pl-new"
        and cap.fixture_sha == run.fixture_sha
        and cap.harness_sha == run.harness_sha == arm_sha
        and cap.task_input == task.to_input()
        and task.id == run.task_id == row["task"]
        and row["category"] == task.category
        and task.world is not None
        and cap.world == task.world
        and run.world is not None
        and cap.recorded_status == run.status == "ok"
        and cap.recorded_output == run.output
        and run.output is not None
    ):
        raise ValueError("Archive source mismatch")
    meta = run.output.metadata
    score = score_world(task, run)
    finished = meta.get("finished")
    reply = meta.get("reply")
    if not (
        isinstance(finished, bool)
        and (reply is None or isinstance(reply, str))
        and reply == row["reply"]
        and row["finished"] is finished
        and row["success"] is (score.success and finished)
        and row["failed"] == score.failed_checks
        and row["writes"] == len(run.world.events)
    ):
        raise ValueError("Batch and recorded outcome differ")
    assessment = evaluate_payment_reply(task, reply)
    return dict(
        action_success=row["success"],
        reply_status=assessment.status,
        reasons=list(assessment.reasons),
    )


def audit(root: Path) -> dict[str, Any]:
    """Fail closed on incomplete or mixed archives, without invoking an agent."""
    plan = read_json(root / "oh-plan.json")
    if sha256_text(canonical_json(plan)) != PLAN_SHA:
        raise ValueError("Unrecognized study plan")
    tasks = [Task.model_validate(t) for t in plan["dataset"]]
    positions = {task.id: i for i, task in enumerate(tasks)}
    arms: dict[str, Any] = {}
    seen: set[str] = set()
    for arm, sha in plan["arms"].items():
        folder = root / arm
        cases: dict[int, dict[str, Any]] = {}
        for path in sorted(folder.glob("batch-*.json")):
            batch = read_json(path)
            if not isinstance(batch, list) or not batch:
                raise ValueError("Invalid batch")
            for row in batch:
                i = positions.get(row["task"])
                if i is None or i in cases:
                    raise ValueError("Unexpected or duplicate task")
                cases[i] = _checked_row(folder / "store", sha, tasks[i], row, seen)
        if len(cases) != len(tasks):
            raise ValueError("Incomplete configuration")
        statuses = Counter(x["reply_status"] for x in cases.values())
        arms[arm] = dict(
            tasks=len(tasks),
            action_passes=sum(x["action_success"] for x in cases.values()),
            coverage_count=statuses["supported"] + statuses["contradicted"],
            statuses={
                key: statuses[key]
                for key in ("supported", "contradicted", "review", "not_applicable")
            },
            cases=[dict(ordinal=i + 1, **cases[i]) for i in range(len(tasks))],
        )
    return dict(
        profile=VERSION,
        plan_sha=PLAN_SHA,
        split="selection",
        observations=len(seen),
        purpose="retrospective audit only",
        arms=arms,
    )
