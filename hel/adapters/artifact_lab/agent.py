"""Adapter for build tasks in an external artifact lab (ADR-0016).

A task asks for a deliverable (one SVG per side of a print product). A *builder*
produces it and the lab's own check measures it. Both go through the tool gateway, so
a run has a cassette and replays like any other:

``builder``  makes the files and reports what the build cost (USD and minutes).
``measure``  runs the lab's check on every side. It costs nothing and is not timed.

The only builder so far is ``recorded``: it takes a build that already exists in the
lab's ``results/``, with the cost that build was recorded with. It lets the whole
pipeline (scoring, pairing, reports) run on real builds without a model call. A
recorded build is one sample of a stochastic builder; this adapter is deterministic
only because it replays that sample. A live builder will be a separate, stochastic
adapter with a spend cap.

The harness file ``policies/builder.yaml`` selects the builder. Cost units are USD.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hel.adapters.artifact_lab import lab
from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.core.util import read_json, sha256_file, short_id
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.twin.world import World

BUILDER = "policies/builder.yaml"
CONTRACT = 1

TAXONOMY: dict[str, str] = {
    "runtime_error": "the builder or the lab's check stopped with an error",
    "budget_exceeded": "the build cost more than the harness budget",
    "side_missing": "a side of the product was not delivered",
    "gate_failed": "a delivered side fails one of the lab's gates",
}


class BuilderPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["recorded"]
    # task id -> name of a directory in the lab's results/
    results: dict[str, str] = Field(default_factory=dict)


def _catalog(fixture_dir: Path) -> dict[str, Any]:
    catalog: dict[str, Any] = read_json(fixture_dir / "catalog.json")
    if catalog.get("contract") != CONTRACT:
        raise lab.LabError(f"catalog contract {catalog.get('contract')!r}, expected {CONTRACT}")
    return catalog


class ArtifactLabAdapter:
    agent_id = "artifact-lab"
    deterministic = True  # a replay of recorded builds; see the module docstring
    repeats = 1
    max_workers = 4  # the lab's check is a local subprocess

    def validate(self, harness: Harness) -> list[str]:
        try:
            BuilderPolicy.model_validate(harness.yaml(BUILDER))
        except Exception as exc:
            return [f"{BUILDER}: {exc}"]
        return []

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        catalog = _catalog(fixture_dir)
        cli = str(catalog["cli"])

        def entry(task_id: str) -> dict[str, Any]:
            try:
                row: dict[str, Any] = catalog["tasks"][task_id]
            except KeyError:
                raise lab.LabError(f"task {task_id!r} is not in the dataset catalog") from None
            if lab.task_sha(lab.lab_root(), row["dir"]) != row["sha"]:
                raise lab.LabError(f"task {task_id!r} changed in the lab since the dataset build")
            return row

        def builder(args: dict[str, Any]) -> dict[str, Any]:
            policy = BuilderPolicy.model_validate(args["builder"])
            row = entry(args["task_id"])
            result = policy.results.get(args["task_id"])
            if result is None:
                raise lab.LabError(f"no recorded build for task {args['task_id']!r}")
            built = lab.recorded_build(lab.lab_root(), result, row["dir"], row["sides"])
            return {
                "output": built,
                "cost_units": built["usd"]["agents"] + built["usd"]["assets"],
                "latency_ms": built["minutes"] * 60_000.0,
            }

        def measure(args: dict[str, Any]) -> dict[str, Any]:
            row = entry(args["task_id"])
            measured = lab.measure(lab.lab_root(), cli, row["dir"], args["source"], row["sides"])
            return {"output": {"sides": measured}, "cost_units": 0.0, "latency_ms": 0.0}

        return {"builder": Tool("builder", builder), "measure": Tool("measure", measure)}

    def fixture_sha(self, fixture_dir: Path) -> str:
        # The catalog holds a hash of every task file and picture.
        path = fixture_dir / "catalog.json"
        return sha256_file(path) if path.is_file() else "missing"

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        policy = BuilderPolicy.model_validate(harness.yaml(BUILDER))
        built = gateway.call(
            "builder",
            {"task_id": task.task_id, "builder": policy.model_dump()},
            operation="builder.call",
        )
        measured = gateway.call("measure", {"task_id": task.task_id, "source": built["source"]})
        sides: dict[str, Any] = measured["sides"]
        # Sorted: a cassette does not keep the order of the sides.
        passed = sorted(
            s for s, row in sides.items() if row.get("delivered") and row.get("gates_pass")
        )
        return AgentOutput(
            results=passed,
            metadata={
                "build": {k: built[k] for k in ("kind", "result", "usd", "minutes", "replies")},
                "measure": sides,
            },
        )

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        if scored.score.success:
            return None
        task, run, score = scored.task, scored.run, scored.score

        def failure(category: str, summary: str) -> Failure:
            return Failure(
                failure_id=short_id("fl", run.run_id, category),
                run_id=run.run_id,
                trace_id=run.trace_id,
                task_id=task.id,
                family_id=task.family_id,
                category=category,
                severity="critical" if task.critical else "medium",
                summary=summary,
                evidence={
                    "task_category": task.category,
                    "failed_checks": score.failed_checks,
                    "measure": run.output.metadata.get("measure") if run.output else None,
                },
            )

        if run.status == "budget_exceeded":
            return failure("budget_exceeded", run.error or "budget exceeded")
        if run.status != "ok" or run.output is None:
            return failure("runtime_error", run.error or "no output")
        missing = [c for c in score.failed_checks if c.endswith("not delivered")]
        if missing:
            return failure("side_missing", "; ".join(missing))
        return failure("gate_failed", "; ".join(score.failed_checks))

    def artifact_hints(self) -> dict[str, list[str]]:
        return {category: [BUILDER] for category in TAXONOMY}
