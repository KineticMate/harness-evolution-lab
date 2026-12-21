"""Synthesize executable regression tasks from failed recorded runs.

A synthesized regression is a plain ``Task`` (exportable to JSONL) backed by the
recorded ``ReplayCapsule`` initial ``WorldSpec`` and checks validated against
``hel.twin.checks``. Untrusted trace text is never evaluated as code, and
``sealed`` splits are rejected in both directions.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from hel.core.types import Check, Model, Perturbation, ScoredRun, Span, Split, Task, WorldSpec
from hel.core.util import read_jsonl, short_id, write_jsonl
from hel.evaluation.runner import load_capsule, load_run, load_spans, load_world
from hel.evaluation.scorers import score_run


class RegressionError(ValueError):
    """Raised when a recorded run cannot safely become a regression task."""


class SynthesizedRegression(Model):
    """A validated regression ``Task`` paired with its source run provenance."""

    source_run_id: str
    source_trace_id: str
    source_capsule_id: str
    fixture_id: str
    fixture_sha: str
    inferred_perturbations: list[Perturbation]
    task: Task


def infer_perturbations(
    spans: list[Span], existing: list[Perturbation] | None = None
) -> list[Perturbation]:
    """Infer deterministic tool-error perturbations from recorded error spans.

    Tools that already declare perturbations in ``existing`` are left untouched so
    known scenario faults are not duplicated.
    """
    declared_tools = {p.tool for p in (existing or [])}
    error_counts: Counter[tuple[str, str]] = Counter()
    order: list[tuple[str, str]] = []
    for span in spans:
        if span.operation != "tool" or not span.tool_name or not span.error_type:
            continue
        if span.tool_name in declared_tools:
            continue
        key = (span.tool_name, span.error_type)
        if key not in error_counts:
            order.append(key)
        error_counts[key] += 1
    return [
        Perturbation(tool=tool, kind="error", error=error, times=error_counts[(tool, error)])
        for tool, error in order
    ]


def regression_from_run(
    run_id: str,
    *,
    checks: list[Check],
    category: str,
    split: Split = "dev",
    family_id: str | None = None,
    task_id: str | None = None,
    dataset_version: str = "regression-v1",
    critical: bool = False,
    require_failure: bool = True,
) -> SynthesizedRegression:
    """Build a validated regression ``Task`` from a recorded stateful run."""
    if split == "sealed":
        raise RegressionError("cannot synthesize regressions into the sealed split")
    if not checks:
        raise RegressionError("at least one trusted Check is required")

    run = load_run(run_id)
    capsule = load_capsule(run_id)
    spans = load_spans(run_id)

    if capsule.world is None:
        raise RegressionError(f"run {run_id!r} has no recorded WorldSpec")
    if capsule.checkpoints is not None:
        recorded_world = load_world(run_id)
        if recorded_world.get("initial") != capsule.world.state:
            raise RegressionError(
                f"initial state mismatch between capsule and world.json for run {run_id!r}"
            )

    inferred = infer_perturbations(spans, capsule.world.perturbations)
    world = WorldSpec(
        seed=capsule.world.seed,
        state=capsule.world.state,
        perturbations=[*capsule.world.perturbations, *inferred],
    )
    validated_checks = [Check.model_validate(c.model_dump()) for c in checks]
    task = Task(
        id=task_id or short_id("reg", run_id),
        family_id=family_id or short_id("fam_reg", capsule.task_input.task_id, run_id),
        category=category,
        split=split,
        dataset_version=dataset_version,
        query=capsule.task_input.query,
        critical=critical,
        world=world,
        checks=validated_checks,
    )

    if require_failure:
        scored = score_run(task, run)
        if scored.success and run.status == "ok":
            raise RegressionError(
                f"source run {run_id!r} already passes all regression checks; refusing vacuous test"
            )

    return SynthesizedRegression(
        source_run_id=run.run_id,
        source_trace_id=run.trace_id,
        source_capsule_id=capsule.capsule_id,
        fixture_id=capsule.fixture_id,
        fixture_sha=capsule.fixture_sha,
        inferred_perturbations=inferred,
        task=task,
    )


def regression_from_scored(
    scored: ScoredRun,
    *,
    split: Split = "dev",
    family_id: str | None = None,
    task_id: str | None = None,
    dataset_version: str = "regression-v1",
    require_failure: bool = True,
) -> SynthesizedRegression:
    """Build a regression ``Task`` from a non-sealed ``ScoredRun``."""
    if scored.task.split == "sealed":
        raise RegressionError("cannot synthesize regressions from the sealed split")
    return regression_from_run(
        scored.run.run_id,
        checks=list(scored.task.checks),
        category=scored.task.category,
        split=split,
        family_id=family_id,
        task_id=task_id,
        dataset_version=dataset_version,
        critical=scored.task.critical,
        require_failure=require_failure,
    )


def export_regression_suite(regressions: list[SynthesizedRegression], path: Path) -> Path:
    """Write synthesized regression tasks to a JSONL file."""
    if any(r.task.split == "sealed" for r in regressions):
        raise RegressionError("cannot export sealed tasks into a regression suite")
    write_jsonl(path, [r.task.model_dump() for r in regressions])
    return path


def load_regression_suite(path: Path) -> list[Task]:
    """Load and validate regression tasks from JSONL, rejecting sealed entries."""
    tasks = [Task.model_validate(row) for row in read_jsonl(path)]
    if any(t.split == "sealed" for t in tasks):
        raise RegressionError(f"regression suite {path} must not contain sealed tasks")
    return tasks
