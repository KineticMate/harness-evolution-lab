"""Offline conformance probes for cassette-backed AgentAdapters."""

from __future__ import annotations

import math
from typing import Any

from hel.core.adapter import AgentAdapter
from hel.core.harness import Harness
from hel.core.types import RunRecord, Task
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import execute, load_cassette, load_spans
from hel.evaluation.scorers import score_run
from hel.replay.engine import event_playback
from hel.twin.world import World


class ContractError(ValueError):
    pass


def check_trace(run: RunRecord, permissions: dict[str, bool]) -> None:
    spans = load_spans(run.run_id)
    entries = load_cassette(run.run_id)
    if run.status != "ok" or run.output is None or not spans:
        raise ContractError(f"{run.run_id}: missing successful execution or trace ({run.status})")
    seen: set[str] = set()
    for seq, span in enumerate(spans, 1):
        if (
            span.seq != seq
            or span.span_id in seen
            or (span.parent_span_id is not None and span.parent_span_id not in seen)
            or (span.run_id, span.trace_id, span.task_id, span.harness_sha)
            != (run.run_id, run.trace_id, run.task_id, run.harness_sha)
        ):
            raise ContractError("invalid span lineage")
        seen.add(span.span_id)
    calls = [s for s in spans if s.tool_name is not None]
    if (
        len(calls) != len(entries)
        or len(entries) != run.tool_calls
        or run.live_tool_calls != len(entries)
    ):
        raise ContractError("missing tool evidence")
    for seq, (span, entry) in enumerate(zip(calls, entries, strict=True), 1):
        if (
            entry.seq != seq
            or span.tool_name != entry.tool
            or permissions.get(entry.tool) != entry.writes
            or (entry.writes and run.world is None)
        ):
            raise ContractError("undeclared tool or invalid write permission")
        for value, observed in (
            (entry.cost_units, span.cost_units),
            (entry.latency_ms, span.duration_ms),
        ):
            if not math.isfinite(value) or value < 0 or round(value, 6) != observed:
                raise ContractError("invalid tool cost or timing")
    if (
        round(sum(e.cost_units for e in entries), 6) != run.cost_units
        or round(sum(e.latency_ms for e in entries), 3) != run.latency_ms
    ):
        raise ContractError("run totals disagree with cassette")


def probe(adapter: AgentAdapter, harness: Harness, dataset: Dataset, task: Task) -> RunRecord:
    """Use a deterministic executor or an injected fixed model in a disposable store."""
    if (
        adapter.agent_id != harness.manifest.adapter
        or adapter.repeats < 1
        or adapter.max_workers < 1
        or adapter.validate(harness)
    ):
        raise ContractError("invalid adapter or harness")
    if dataset.split != "dev" or task not in dataset.tasks:
        raise ContractError("only public DEV fixtures are supported")
    fixture = dataset.fixture_dir
    sha = adapter.fixture_sha(fixture)
    tools = adapter.tools(fixture, World(task.world.state) if task.world else None)
    permissions = {key: tool.writes for key, tool in tools.items()}
    if not sha or any(key != tool.name for key, tool in tools.items()):
        raise ContractError("missing fixture hash or tool name mismatch")
    runs = []
    for repeat in range(2):
        run = execute(
            task.to_input(),
            harness,
            fixture,
            fixture_id=dataset.dataset_id,
            adapter=adapter,
            use_cache=False,
            repeat=repeat,
            world=task.world,
        )
        check_trace(run, permissions)
        if run.fixture_sha != sha:
            raise ContractError("fixture changed between samples")
        runs.append(run)
    a, b = runs
    if (a.output, a.world, a.cost_units, a.latency_ms) != (
        b.output,
        b.world,
        b.cost_units,
        b.latency_ms,
    ) or load_cassette(a.run_id) != load_cassette(b.run_id):
        raise ContractError("fixed executor did not reproduce")
    if not event_playback(a.run_id).passed:
        raise ContractError("offline playback failed")
    return a


def runtime_report(adapter: AgentAdapter, harness: Harness, dataset: Dataset) -> dict[str, Any]:
    runs = [probe(adapter, harness, dataset, task) for task in dataset.tasks]
    passed = [score_run(task, run).success for task, run in zip(dataset.tasks, runs, strict=True)]
    entries = [e for r in runs for e in load_cassette(r.run_id)]
    return dict(
        adapter=adapter.agent_id,
        harness_sha=harness.sha,
        fixture_sha=runs[0].fixture_sha,
        successes=sum(passed),
        outcomes=passed,
        tool_units=round(sum(e.cost_units for e in entries if e.tool != "model"), 6),
        simulated_model_usd=round(sum(e.cost_units for e in entries if e.tool == "model"), 6),
    )
