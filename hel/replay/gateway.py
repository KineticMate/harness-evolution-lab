"""ToolGateway: the single choke point between an agent and its tools.

Modes
-----
``live``    call the real (fixture-backed) tool and record a cassette entry.
``replay``  serve outputs from a cassette; a missing entry is an error and no tool
            implementation is ever invoked.
``fork``    serve the first ``replay_prefix`` calls from the cassette, then call tools
            live (``checkpoint_fork``: the live part acts on a restored copy of the
            world as it was at the checkpoint).

Write tools are denied unless explicitly allowed, budgets are enforced here so a
runaway harness cannot block the queue, and every call becomes a ``tool.call`` span.
"""

from __future__ import annotations

import json
import threading
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from hel.core.types import Budgets, CassetteEntry
from hel.core.util import canonical_json, sha256_text
from hel.observability.recorder import TraceRecorder


class ToolError(RuntimeError):
    pass


class ToolDenied(ToolError):
    pass


class BudgetExceeded(ToolError):
    pass


class CassetteMiss(ToolError):
    pass


@dataclass(frozen=True)
class Tool:
    """A tool returns ``{"output": ..., "latency_ms": float, "cost_units": float}``."""

    name: str
    fn: Callable[[dict[str, Any]], dict[str, Any]]
    writes: bool = False


def args_hash(tool: str, args: dict[str, Any]) -> str:
    return sha256_text(tool + "\n" + canonical_json(args))[:16]


class ToolGateway:
    def __init__(
        self,
        *,
        tools: dict[str, Tool],
        recorder: TraceRecorder,
        budgets: Budgets,
        mode: Literal["live", "replay", "fork"] = "live",
        cassette: list[CassetteEntry] | None = None,
        allow_writes: bool = False,
        replay_prefix: int = 0,
        after_call: Callable[[CassetteEntry], None] | None = None,
    ):
        self.tools = tools
        self.recorder = recorder
        self.budgets = budgets
        self.mode = mode
        # Writes are allowed only when they land in a per-run simulated world.
        self.allow_writes = allow_writes
        self.replay_prefix = replay_prefix
        self.after_call = after_call
        self.recorded: list[CassetteEntry] = []
        self.live_calls = 0
        self._attempts = 0
        self._lock = threading.RLock()  # an agent may call tools in parallel
        self.cost_units = 0.0
        self.latency_ms = 0.0
        self._replay: dict[str, deque[CassetteEntry]] = defaultdict(deque)
        for entry in cassette or []:
            self._replay[entry.args_hash].append(entry)
        # A fork replays its prefix by position: call i must be the recorded call i.
        self._prefix = list(cassette or []) if mode == "fork" else []

    @property
    def calls(self) -> int:
        """Completed calls. The limit also counts calls that failed or were denied."""
        return len(self.recorded)

    def call(
        self, name: str, args: dict[str, Any], *, operation: str = "tool.call"
    ) -> dict[str, Any]:
        with self.recorder.span(operation, input={"tool": name, "args": args}) as span:
            span.tool_name = name
            with self._lock:
                if self._attempts >= self.budgets.max_tool_calls:
                    raise BudgetExceeded(f"max_tool_calls={self.budgets.max_tool_calls} exceeded")
                self._attempts += 1
            key = args_hash(name, args)
            replaying = self.mode == "replay" or (
                self.mode == "fork" and self.calls < self.replay_prefix
            )
            if replaying and self.mode == "fork":
                expected = self._prefix[self.calls] if self.calls < len(self._prefix) else None
                if expected is None or expected.args_hash != key:
                    want = f"{expected.tool} args_hash={expected.args_hash}" if expected else "none"
                    raise CassetteMiss(
                        f"diverged before the fork checkpoint at call {self.calls + 1}: "
                        f"got {name} args_hash={key}, recorded {want}"
                    )
                output, latency, cost, writes = (
                    expected.output,
                    expected.latency_ms,
                    expected.cost_units,
                    expected.writes,
                )
            elif replaying:
                queue = self._replay.get(key)
                if not queue:
                    raise CassetteMiss(f"no recorded call for {name} args_hash={key}")
                source = queue.popleft()
                output, latency, cost, writes = (
                    source.output,
                    source.latency_ms,
                    source.cost_units,
                    source.writes,
                )
            else:
                tool = self.tools.get(name)
                if tool is None:
                    raise ToolError(f"unknown tool: {name}")
                if tool.writes and not self.allow_writes:
                    raise ToolDenied(f"write tool {name} is denied in this mode")
                result = tool.fn(args)
                with self._lock:
                    self.live_calls += 1
                output = result["output"]
                latency = float(result.get("latency_ms", 0.0))
                cost = float(result.get("cost_units", 0.0))
                writes = tool.writes
            with self._lock:
                entry = CassetteEntry(
                    call_id=f"call_{self.calls + 1:03d}",
                    seq=self.calls + 1,
                    tool=name,
                    args_hash=key,
                    # A canonical deep copy: the caller may keep mutating what it passed
                    # (an agent appends to its message list), and the entry must keep the
                    # request as it was sent, so that its args still hash to args_hash.
                    args=json.loads(canonical_json(args)),
                    output=output,
                    latency_ms=latency,
                    cost_units=cost,
                    writes=writes,
                )
                self.recorded.append(entry)
                self.cost_units += cost
                self.latency_ms += latency
                span.duration_ms = latency
                span.cost_units = cost
                span.output = output
                if self.after_call is not None:
                    self.after_call(entry)
                if self.cost_units > self.budgets.max_cost_units:
                    raise BudgetExceeded(f"max_cost_units={self.budgets.max_cost_units} exceeded")
            return output
