"""DEV-only diagnosis of gaps in a finite, measured action catalogue.

This module does not decide that a task is globally impossible.  It can only
state that every supplied, measured alternative left a particular observable
failure unchanged.  The caller owns the action catalogue and the actual runs.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from hel.core.types import ScoredRun, Span


def _index(rows: Sequence[ScoredRun], expected: set[str] | None = None) -> dict[str, ScoredRun]:
    if not rows:
        raise ValueError("Capability diagnosis needs nonempty DEV observations")
    indexed = {row.task.id: row for row in rows}
    if len(indexed) != len(rows):
        raise ValueError("Capability diagnosis has duplicate task observations")
    if any(row.task.split != "dev" for row in rows):
        raise PermissionError("Capability diagnosis accepts DEV observations only")
    # Non-replayed local tool calls also increment live_tool_calls.
    if any(
        row.run.task_id != row.task.id
        or row.run.status != "ok"
        or row.run.output is None
        or row.run.error is not None
        or row.run.mode != "offline"
        for row in rows
    ):
        raise ValueError("Capability diagnosis requires completed offline execution evidence")
    if len({(r.run.harness_sha, r.run.fixture_sha) for r in rows}) != 1:
        raise ValueError("Mixed harness or fixture observations")
    if expected is not None and set(indexed) != expected:
        raise ValueError("Capability diagnosis alternatives must align with baseline tasks")
    return indexed


def _constraint_stage(spans: Sequence[Span], task_id: str) -> str | None:
    """Classify only the trace shape, without interpreting task text."""
    if any(span.task_id != task_id for span in spans):
        raise ValueError("Capability diagnosis has an unaligned trace")
    extract = [span for span in spans if span.operation == "constraint.extract"]
    if not extract:
        return "missing_extraction"
    output = extract[-1].output
    if not isinstance(output, dict):
        return "missing_extraction"
    excluded = output.get("excluded")
    if not isinstance(excluded, list) or not excluded:
        return "empty_extraction"
    filtered = [span for span in spans if span.operation == "constraint.filter"]
    if not filtered:
        return "missing_filter"
    filter_output = filtered[-1].output
    if not isinstance(filter_output, dict):
        return "under_specified_filter"
    removed = filter_output.get("removed")
    if type(removed) is not int or removed <= 0:
        return "under_specified_filter"
    return "filter_applied"


def _alternative_summary(
    baseline: Mapping[str, ScoredRun], alternatives: Mapping[str, Mapping[str, ScoredRun]]
) -> dict[str, int]:
    changed = repaired = regressed = 0
    for task_id, original in baseline.items():
        values = [candidate[task_id].score for candidate in alternatives.values()]
        if any(score != original.score for score in values):
            changed += 1
        if not original.score.success and any(score.success for score in values):
            repaired += 1
        if original.score.success and any(not score.success for score in values):
            regressed += 1
    return {"changed_tasks": changed, "repaired_tasks": repaired, "regressed_tasks": regressed}


def _observed_pool(spans: Sequence[Span]) -> set[str]:
    """Return product identifiers that actually appeared in tool observations."""
    pool: set[str] = set()
    for span in spans:
        if span.operation != "tool.call" or not isinstance(span.output, dict):
            continue
        rows = span.output.get("results")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                pool.add(row["id"])
    return pool


def _stage(row: ScoredRun, spans: Sequence[Span]) -> str:
    """Localize a failed ranked retrieval from its observed output and pool."""
    if row.score.forbidden_hits:
        return _constraint_stage(spans, row.task.id) or "constraints"
    output = row.run.output
    if output is None or not row.task.relevant_groups:
        return "unclassified"
    returned = set(output.results)
    missed = [group for group in row.task.relevant_groups if not returned.intersection(group)]
    if not missed:
        return "unclassified"
    pool = _observed_pool(spans)
    if not pool:
        return "retrieval"
    in_pool = [group for group in missed if pool.intersection(group)]
    outside_pool = [group for group in missed if not pool.intersection(group)]
    if outside_pool and not in_pool:
        return "retrieval"
    if in_pool and not outside_pool:
        return "ranking"
    if in_pool and outside_pool:
        return "retrieval_and_ranking"
    return "unclassified"


def diagnose(
    baseline: list[ScoredRun],
    spans: dict[str, list[Span]],
    alternatives: dict[str, list[ScoredRun]],
) -> dict[str, Any]:
    """Catalog measured DEV failures and locate a replicated constraint gap.

    ``alternatives`` must contain complete, task-aligned evaluations of every
    permitted action under study.  Successful alternatives are evidence against
    a gap.  The returned ``repair_ids`` are DEV task IDs only and should never
    be mixed with SELECTION, sealed, or final-evaluation data.
    """
    base = _index(baseline)
    task_ids = set(base)
    if set(spans) != task_ids:
        raise ValueError("Capability diagnosis requires one trace collection per baseline task")
    options = {name: _index(rows, task_ids) for name, rows in alternatives.items()}
    if not options:
        raise ValueError("Capability diagnosis needs at least one measured alternative")

    for candidate in options.values():
        for task_id, baseline_row in base.items():
            if (
                candidate[task_id].task != baseline_row.task
                or candidate[task_id].run.fixture_sha != baseline_row.run.fixture_sha
            ):
                raise ValueError("Capability diagnosis alternatives must preserve task definitions")

    for task_id, trace in spans.items():
        if not trace:
            raise ValueError("Capability diagnosis requires nonempty traces")
        row = base[task_id]
        if any(
            span.run_id != row.run.run_id
            or span.trace_id != row.run.trace_id
            or span.harness_sha != row.run.harness_sha
            for span in trace
        ):
            raise ValueError("Capability diagnosis trace identity does not match baseline run")
        _constraint_stage(trace, task_id)

    persistent: list[dict[str, Any]] = []
    for task_id, row in sorted(base.items()):
        if row.score.success:
            continue
        candidates = [candidate[task_id] for candidate in options.values()]
        if any(candidate.score.success for candidate in candidates):
            continue
        stage = _stage(row, spans[task_id])
        persistent.append(
            {
                "task_id": task_id,
                "family_id": row.task.family_id,
                "stage": stage,
                "baseline_forbidden_hits": row.score.forbidden_hits,
                "alternative_forbidden_hits": {
                    name: candidate[task_id].score.forbidden_hits
                    for name, candidate in options.items()
                },
            }
        )

    by_stage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in persistent:
        by_stage[str(record["stage"])].append(record)
    groups = [
        {
            "stage": stage,
            "tasks": len(records),
            "families": len({str(record["family_id"]) for record in records}),
            "task_ids": [str(record["task_id"]) for record in records],
        }
        for stage, records in sorted(by_stage.items())
    ]
    repairable_stages = {"missing_extraction", "empty_extraction", "under_specified_filter"}
    eligible = [
        record
        for record in persistent
        if record["stage"] in repairable_stages
        and record["baseline_forbidden_hits"] > 0
        and all(hit > 0 for hit in record["alternative_forbidden_hits"].values())
    ]
    support: dict[str, set[str]] = defaultdict(set)
    for record in eligible:
        support[record["stage"]].add(record["family_id"])
    supported = [record for record in eligible if len(support[record["stage"]]) >= 2]
    stage_counts = Counter(str(record["stage"]) for record in supported)
    target = "constraints" if stage_counts else None
    competing = [
        {
            **group,
            "covered_by_constraint_synthesis": group["stage"] in repairable_stages,
        }
        for group in groups
        if group["stage"] not in repairable_stages
    ]
    return {
        "scope": "measured_dev_actions_only",
        "baseline_tasks": len(base),
        "alternatives": sorted(options),
        "alternative_controls": _alternative_summary(base, options),
        "persistent_failures": len(persistent),
        "persistent_constraint_failures": sum(
            record["baseline_forbidden_hits"] > 0 for record in persistent
        ),
        "groups": groups,
        "competing_stages": competing,
        "uncovered_stages": [group["stage"] for group in competing],
        "synthesis_grammar": {
            "name": "constraint_phrase_rules_v1",
            "covered_stages": sorted(repairable_stages),
        },
        "repair_ids": sorted(str(record["task_id"]) for record in supported),
        "target": target,
        "target_stage_counts": dict(sorted(stage_counts.items())),
        "claim": (
            "Observed persistent failure across supplied DEV alternatives"
            if target
            else "No replicated constraint gap established from supplied DEV alternatives"
        ),
    }
