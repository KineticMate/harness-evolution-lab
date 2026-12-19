"""Failure Analyzer: classify failed DEV runs, cluster them, build an Evidence Pack.

The pack is the *only* thing a proposer learns about behaviour. It is built from
the DEV split exclusively and contains representative examples, not raw traces.
Text inside it (queries, titles) is untrusted data, never instructions.
"""

from __future__ import annotations

from collections import defaultdict
from math import fsum, isfinite
from typing import Any

from hel.core.adapter import AgentAdapter
from hel.core.harness import Harness
from hel.core.types import EvidencePack, Failure, FailureCluster, ScoredRun
from hel.core.util import short_id
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import load_spans, summarize

MAX_EXAMPLES = 6
_SEVERITY_ORDER = ["low", "medium", "high", "critical"]


def _clusters(
    harness: Harness, failures: list[Failure], adapter: AgentAdapter, sample_size: int
) -> list[FailureCluster]:
    grouped: dict[str, list[Failure]] = defaultdict(list)
    for failure in failures:
        grouped[failure.category].append(failure)
    hints = adapter.artifact_hints()
    clusters: list[FailureCluster] = []
    for category, items in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        # one example per family first, so the sample is not a pile of paraphrases
        representative: list[Failure] = []
        seen: set[str] = set()
        for failure in items:
            if failure.family_id not in seen:
                seen.add(failure.family_id)
                representative.append(failure)
        examples = (representative + [f for f in items if f not in representative])[:MAX_EXAMPLES]
        clusters.append(
            FailureCluster(
                cluster_id=short_id("fc", harness.sha, category, n=8),
                category=category,
                count=len(items),
                sample_size=sample_size,
                severity=max((f.severity for f in items), key=_SEVERITY_ORDER.index),
                trace_ids=[f.trace_id for f in examples],
                observed_pattern=items[0].summary,
                linked_artifacts=hints.get(category, []),
                examples=[{"trace_id": f.trace_id, **f.evidence} for f in examples],
            )
        )
    return clusters


def analyze(
    harness: Harness, dataset: Dataset, scored: list[ScoredRun], adapter: AgentAdapter
) -> tuple[list[Failure], EvidencePack]:
    if dataset.split != "dev":
        raise PermissionError("evidence may only be built from the DEV split")
    failures: list[Failure] = []
    for item in scored:
        failure = adapter.diagnose(item, load_spans(item.run.run_id), dataset.fixture_dir)
        if failure is not None:
            failures.append(failure)

    clusters = _clusters(harness, failures, adapter, len(scored))
    manifest = harness.manifest
    pack = EvidencePack(
        harness_sha=harness.sha,
        dataset=dataset.describe(),
        baseline_metrics=summarize(scored),
        clusters=clusters,
        constraints={
            "allowed_mutations": manifest.allowed_mutations,
            "max_changed_files": manifest.max_changed_files,
            "max_patch_lines": manifest.max_patch_lines,
        },
    )
    return failures, pack


def repeat_evidence_archive(
    repeats: list[list[ScoredRun]], failures: list[Failure]
) -> dict[str, Any]:
    """Return a complete, repeat-order-invariant DEV-only evidence archive."""
    _validate_repeats(repeats)
    observation_by_run = {item.run.run_id: item for repeat in repeats for item in repeat}
    if len({failure.run_id for failure in failures}) != len(failures):
        raise ValueError("repeat evidence has duplicate diagnoses")
    for failure in failures:
        item = observation_by_run.get(failure.run_id)
        if item is None or item.score.success:
            raise ValueError("repeat evidence diagnosis has no failed observation")
        _validate_failure(failure, item)
    by_run = {failure.run_id: failure for failure in failures}
    tasks: dict[str, dict[str, Any]] = {}
    costs: list[float] = []
    for item in (item for repeat in repeats for item in repeat):
        costs.append(item.run.cost_units)
        entry = tasks.setdefault(
            item.task.id,
            {
                "task_id": item.task.id,
                "family_id": item.task.family_id,
                "category": item.task.category,
                "critical": item.task.critical,
                "success_trace_ids": [],
                "failure_trace_ids": [],
                "failures": [],
                "costs": [],
                "runs": [],
            },
        )
        entry["runs"].append(
            {
                "run_id": item.run.run_id,
                "trace_id": item.run.trace_id,
                "cost_units": item.run.cost_units,
                "success": item.score.success,
            }
        )
        entry["costs"].append(item.run.cost_units)
        if item.score.success:
            entry["success_trace_ids"].append(item.run.trace_id)
        else:
            entry["failure_trace_ids"].append(item.run.trace_id)
            observed_failure = by_run.get(item.run.run_id)
            if observed_failure is not None:
                entry["failures"].append(
                    {
                        "category": observed_failure.category,
                        "severity": observed_failure.severity,
                        "trace_id": observed_failure.trace_id,
                    }
                )
    ordered: dict[str, dict[str, Any]] = {}
    for task_id, entry in sorted(tasks.items()):
        entry["runs"].sort(key=lambda row: str(row["run_id"]))
        successes = sorted(entry.pop("success_trace_ids"))
        failures_for_task = sorted(entry.pop("failure_trace_ids"))
        task_costs = sorted(entry.pop("costs"))
        entry["success_trace_ids"] = successes
        entry["failure_trace_ids"] = failures_for_task
        entry["matched_success_trace_ids"] = successes
        entry["successes"] = len(successes)
        entry["failures_count"] = len(failures_for_task)
        entry["failures"] = sorted(
            entry["failures"], key=lambda value: (str(value["category"]), str(value["trace_id"]))
        )
        entry["cost_units"] = {
            "total": round(fsum(task_costs), 7),
            "mean": round(fsum(task_costs) / max(1, len(task_costs)), 7),
        }
        ordered[task_id] = entry
    observation_count = sum(len(repeat) for repeat in repeats)
    return {
        "n_repeats": len(repeats),
        "n_tasks": len(ordered),
        "n_observations": observation_count,
        "cost_units": {
            "total": round(fsum(sorted(costs)), 7),
            "mean_per_task_repeat": round(fsum(sorted(costs)) / max(1, observation_count), 7),
        },
        "tasks": ordered,
    }


def analyze_repeats(
    harness: Harness,
    dataset: Dataset,
    repeats: list[list[ScoredRun]],
    adapter: AgentAdapter,
) -> tuple[list[Failure], EvidencePack]:
    """Build bounded proposer evidence from every repeat of a DEV evaluation."""
    if dataset.split != "dev":
        raise PermissionError("evidence may only be built from the DEV split")
    _validate_repeats(repeats, dataset, harness_sha=harness.sha)
    observations = sorted(
        (item for repeat in repeats for item in repeat), key=lambda item: item.run.run_id
    )
    successes: dict[str, list[str]] = defaultdict(list)
    failures: list[Failure] = []
    for item in observations:
        if item.score.success:
            successes[item.task.id].append(item.run.trace_id)
        failure = adapter.diagnose(item, load_spans(item.run.run_id), dataset.fixture_dir)
        if failure is not None:
            _validate_failure(failure, item)
            failures.append(failure)
    failures = sorted(failures, key=lambda item: (item.category, item.task_id, item.trace_id))
    failures = [
        failure.model_copy(
            update={
                "evidence": {
                    **failure.evidence,
                    "matched_success_trace_ids": sorted(successes[failure.task_id]),
                }
            }
        )
        for failure in failures
    ]
    archive = repeat_evidence_archive(repeats, failures)
    clusters = _clusters(harness, failures, adapter, len(observations))
    manifest = harness.manifest
    return failures, EvidencePack(
        harness_sha=harness.sha,
        dataset=dataset.describe(),
        baseline_metrics={
            **summarize(observations),
            "n_tasks": len(dataset.tasks),
            "n_observations": len(observations),
        },
        clusters=clusters,
        constraints={
            "allowed_mutations": manifest.allowed_mutations,
            "max_changed_files": manifest.max_changed_files,
            "max_patch_lines": manifest.max_patch_lines,
            "repeat_summary": {
                key: archive[key]
                for key in ("n_repeats", "n_tasks", "n_observations", "cost_units")
            },
        },
    )


def _validate_repeats(
    repeats: list[list[ScoredRun]],
    dataset: Dataset | None = None,
    *,
    harness_sha: str | None = None,
) -> None:
    if not repeats or not repeats[0]:
        raise ValueError("repeat evidence needs at least one repeat")
    task_ids = [item.task.id for item in repeats[0]]
    if len(set(task_ids)) != len(task_ids):
        raise ValueError("repeat evidence needs unique task ids")
    if dataset is not None and [item.task for item in repeats[0]] != dataset.tasks:
        raise ValueError("repeat evidence tasks do not match the DEV dataset")
    if any([item.task.id for item in repeat] != task_ids for repeat in repeats[1:]):
        raise ValueError("repeat evidence needs identical task lists")
    seen_run_ids: set[str] = set()
    expected_harness_sha = repeats[0][0].run.harness_sha
    expected_fixture_sha = repeats[0][0].run.fixture_sha
    for repeat in repeats:
        for index, item in enumerate(repeat):
            if item.run.run_id in seen_run_ids:
                raise ValueError("duplicate sampled run")
            seen_run_ids.add(item.run.run_id)
            if item.task.split != "dev":
                raise PermissionError("repeat evidence may only contain DEV runs")
            if item.task != repeats[0][index].task:
                raise ValueError("repeat evidence task does not match the first repeat")
            if item.run.task_id != item.task.id:
                raise ValueError("repeat evidence run does not match its task")
            if item.run.harness_sha != expected_harness_sha:
                raise ValueError("repeat evidence mixes harness configurations")
            if harness_sha is not None and item.run.harness_sha != harness_sha:
                raise ValueError("repeat evidence does not match the requested harness")
            if item.run.fixture_sha != expected_fixture_sha:
                raise ValueError("repeat evidence mixes fixtures")
            if not isfinite(item.run.cost_units) or item.run.cost_units < 0:
                raise ValueError("repeat evidence costs must be finite and nonnegative")


def _validate_failure(failure: Failure, item: ScoredRun) -> None:
    if (
        failure.run_id != item.run.run_id
        or failure.trace_id != item.run.trace_id
        or failure.task_id != item.task.id
        or failure.family_id != item.task.family_id
    ):
        raise ValueError("repeat evidence diagnosis does not match its run")
