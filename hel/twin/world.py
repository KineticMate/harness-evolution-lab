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

    def commit_if(
        self,
        operation: str,
        payload: dict[str, Any],
        *,
        expected: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Apply an update only when the current record still has ``expected`` values.

        This is a deliberately small compare-and-set primitive for the disposable
        twin. It makes state rechecks observable in tests without claiming a
        transaction across an external payment system.
        """
        table, record_id = str(payload["table"]), str(payload["id"])
        current = self._state.get(table, {}).get(record_id)
        if current is None or any(current.get(key) != value for key, value in expected.items()):
            return None
        return self.commit(operation, payload)

    def concurrent_commit(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply a write performed by the simulated service, never by the agent.

        The final state includes the race, while state-scoring ignores this event
        when it checks what the evaluated agent wrote.
        """
        before_events = len(self._events)
        after = self.commit(operation, payload)
        self._events[before_events]["actor"] = "concurrent"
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
    world: World | None = None,
) -> dict[str, Tool]:
    """Wrap tools so the simulated service misbehaves as the scenario says.

    An ``error`` perturbation answers the first ``times`` calls of a tool with
    ``{"error": ..., "retryable": true}`` without touching the world; ``latency`` adds
    to the reported latency of the first ``times`` calls. ``already_called`` counts
    calls made before this point (a fork's replayed prefix), so a fault that already
    fired there does not fire again. A ``stale_read`` overlays fields on a read
    result. A ``concurrent_write`` is applied by the simulated service just before
    the selected call, and is labelled separately from agent writes.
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
            for p in faults:
                if p.kind == "concurrent_write" and calls <= p.times:
                    if world is None or p.table is None or p.id is None or not p.set:
                        raise StateError("concurrent_write needs world, table, id and set")
                    world.concurrent_commit(
                        "concurrent_write",
                        {"table": p.table, "id": p.id, "set": p.set},
                    )
            result = tool.fn(args)
            for p in faults:
                if p.kind == "stale_read" and calls <= p.times:
                    output = result.get("output")
                    if not isinstance(output, dict):
                        raise StateError("stale_read needs a mapping tool output")
                    result = {**result, "output": {**output, **p.stale}}
            return {**result, "latency_ms": float(result.get("latency_ms", 0.0)) + extra}

        return Tool(tool.name, fn, writes=tool.writes)

    unknown = set(by_tool) - set(tools)
    if unknown:
        raise StateError(f"perturbation for unknown tools: {sorted(unknown)}")
    return {
        name: wrap(tool, by_tool[name]) if name in by_tool else tool for name, tool in tools.items()
    }
