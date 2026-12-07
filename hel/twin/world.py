"""Simulated world state shared by every tool of one scenario run.

A ``World`` is a set of tables (table -> record id -> record). Tools read it with
``get``/``table`` and change it only through ``commit``, which records one event per
write, so the evaluator can check both the final state and which records changed.

Each run gets its own ``World`` built from the scenario's ``WorldSpec``: nothing a run
writes is visible to another run, and the same spec always starts from the same state.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from typing import Any

from hel.core.types import Perturbation
from hel.replay.gateway import Tool

State = dict[str, dict[str, dict[str, Any]]]


class StateError(ValueError):
    pass


class World:
    def __init__(self, initial: State):
        self._state: State = copy.deepcopy(initial)
        self._events: list[dict[str, Any]] = []

    # ------------------------------------------------------------ protocol (spec 8.2)

    def snapshot(self) -> State:
        return copy.deepcopy(self._state)

    def restore(self, state: State, events: list[dict[str, Any]] | None = None) -> None:
        """Reset to ``state``; ``events`` are the writes that led to it, if known."""
        self._state = copy.deepcopy(state)
        self._events = copy.deepcopy(events or [])

    def commit(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply one write and record it.

        ``payload`` is ``{"table", "id", "set": {...}}`` to update an existing record or
        ``{"table", "id", "insert": {...}}`` to create one. Returns the record after.
        """
        table, record_id = str(payload["table"]), str(payload["id"])
        rows = self._state.setdefault(table, {})
        before = copy.deepcopy(rows.get(record_id))
        if "insert" in payload:
            if before is not None:
                raise StateError(f"{table}/{record_id} already exists")
            rows[record_id] = copy.deepcopy(dict(payload["insert"]))
        elif "set" in payload:
            if before is None:
                raise StateError(f"{table}/{record_id} does not exist")
            rows[record_id] = {**rows[record_id], **copy.deepcopy(dict(payload["set"]))}
        else:
            raise StateError("commit payload needs 'set' or 'insert'")
        after = copy.deepcopy(rows[record_id])
        self._events.append(
            {
                "seq": len(self._events) + 1,
                "operation": operation,
                "table": table,
                "id": record_id,
                "before": before,
                "after": after,
            }
        )
        return after

    def events(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._events)

    # ------------------------------------------------------------ reads

    def get(self, table: str, record_id: str) -> dict[str, Any] | None:
        record = self._state.get(table, {}).get(record_id)
        return copy.deepcopy(record) if record is not None else None

    def table(self, table: str) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._state.get(table, {}))


def perturb(
    tools: dict[str, Tool],
    perturbations: list[Perturbation],
    already_called: dict[str, int] | None = None,
) -> dict[str, Tool]:
    """Wrap tools so the simulated service misbehaves as the scenario says.

    An ``error`` perturbation answers the first ``times`` calls of a tool with
    ``{"error": ..., "retryable": true}`` without touching the world; ``latency`` adds
    to the reported latency of the first ``times`` calls. ``already_called`` counts
    calls made before this point (a fork's replayed prefix), so a fault that already
    fired there does not fire again.
    """
    already_called = already_called or {}
    by_tool: dict[str, list[Perturbation]] = defaultdict(list)
    for p in perturbations:
        by_tool[p.tool].append(p)
    if not by_tool:
        return tools

    def wrap(tool: Tool, faults: list[Perturbation]) -> Tool:
        calls = already_called.get(tool.name, 0)

        def fn(args: dict[str, Any]) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            extra = sum(p.latency_ms for p in faults if p.kind == "latency" and calls <= p.times)
            for p in faults:
                if p.kind == "error" and calls <= p.times:
                    return {
                        "output": {"error": p.error, "retryable": True},
                        "latency_ms": extra,
                        "cost_units": 0.0,
                    }
            result = tool.fn(args)
            return {**result, "latency_ms": float(result.get("latency_ms", 0.0)) + extra}

        return Tool(tool.name, fn, writes=tool.writes)

    unknown = set(by_tool) - set(tools)
    if unknown:
        raise StateError(f"perturbation for unknown tools: {sorted(unknown)}")
    return {
        name: wrap(tool, by_tool[name]) if name in by_tool else tool for name, tool in tools.items()
    }
