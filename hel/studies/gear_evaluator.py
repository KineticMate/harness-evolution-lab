"""Common external scoring boundary for a future P14 offline runner.

Only public DEV fixtures are supported. Engines receive TaskInput values and
return rankings. The evaluator owns labels and rejects missing observations.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from hel.core.types import AgentOutput, RunRecord, Task, TaskInput
from hel.evaluation.scorers import TOP_K, score_run

DEV = "ffe4ce0f65bc4d50033f9c11aeeec2e75258062550ac270d70b88155789466b1"
CATALOG = "8e743b8835417aa56f34e072cad97467b9f7215beaf83c63ac24998db538cb2e"


class Ranking(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    task_id: str
    harness_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    status: Literal["ok", "failed"]
    results: tuple[str, ...] = Field(max_length=TOP_K)


@dataclass(frozen=True)
class Evaluation:
    task_id: str
    harness_sha256: str
    status: str
    success: bool
    forbidden_hits: int


def _read(repo: Path, filename: str, expected: str) -> bytes:
    path = repo.resolve() / "datasets" / "search-v1" / filename
    if path.resolve() != path or not path.is_file():
        raise ValueError("Expected a regular public fixture")
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("Public fixture drift")
    return data


class DevEvaluator:
    def __init__(self, repo: Path):
        data = _read(repo, "dev.jsonl", DEV)
        tasks = [Task.model_validate_json(line) for line in data.splitlines()]
        self._tasks = {t.id: t for t in tasks}
        if len(self._tasks) != 117 or len(tasks) != 117 or any(t.split != "dev" for t in tasks):
            raise ValueError("Invalid public DEV task block")
        products = json.loads(_read(repo, "catalog.json", CATALOG))
        self._products = frozenset(p["id"] for p in products)

    def inputs(self) -> tuple[TaskInput, ...]:
        """Only these redacted projections may cross the task interface."""
        return tuple(task.to_input() for task in self._tasks.values())

    def evaluate_block(
        self, harness_sha256: str, observations: tuple[Ranking, ...]
    ) -> tuple[Evaluation, ...]:
        rows = [Ranking.model_validate(row.model_dump()) for row in observations]
        if len(rows) != len(self._tasks) or {r.task_id for r in rows} != self._tasks.keys():
            raise ValueError("Unmatched DEV exposure")
        outcomes = []
        for row in rows:
            if (
                row.harness_sha256 != harness_sha256
                or len(row.results) != len(set(row.results))
                or not self._products.issuperset(row.results)
                or (row.status == "failed" and row.results)
            ):
                raise ValueError("Invalid ranking or harness mismatch")
            run = RunRecord(
                run_id="p14-offline-" + row.task_id,
                trace_id="external-scoring",
                task_id=row.task_id,
                harness_sha=harness_sha256,
                fixture_sha=CATALOG,
                mode="offline",
                status="ok" if row.status == "ok" else "error",
                output=AgentOutput(results=list(row.results)) if row.status == "ok" else None,
            )
            score = score_run(self._tasks[row.task_id], run)
            outcomes.append(
                Evaluation(
                    row.task_id, harness_sha256, row.status, score.success, score.forbidden_hits
                )
            )
        return tuple(outcomes)
