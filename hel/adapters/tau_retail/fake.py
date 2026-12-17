"""Scripted stand-ins for the Agent SDK agent. Tests use them; no model is called.

``ScriptedRetailAgent`` finds the tau-bench task whose brief it was given and calls its
gold actions through the same tool callback the real agent uses, so a run goes through
the gateway, the cassette and the world exactly as a live one does. Switches make it
fail in typical ways.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from typing import Any

from hel.adapters.tau_retail.agent import AgentRequest, AgentResult
from hel.adapters.tau_retail.domain import WRITES, load

COST_PER_CALL = 0.001  # USD, a flat stand-in for token cost


@cache
def _briefs() -> dict[str, dict[str, Any]]:
    tasks = load("tasks_test") + load("tasks_train")
    return {t["instruction"]: t for t in tasks}


@dataclass
class ScriptedRetailAgent:
    skip_writes: bool = False  # reads everything, changes nothing
    say_outputs: bool = True  # tells the customer the values the task asks for
    stop: str = "completed"

    def __call__(self, request: AgentRequest) -> AgentResult:
        task = _briefs()[request.prompt]
        calls = 0
        for action in task["actions"]:
            if self.skip_writes and action["name"] in WRITES:
                continue
            request.call_tool(action["name"], dict(action["kwargs"]))
            calls += 1
        outputs = " ".join(task.get("outputs") or []) if self.say_outputs else ""
        reply = f"Done. {outputs}".strip()
        return AgentResult(
            reply=reply,
            cost_usd=round(COST_PER_CALL * (calls + 1), 6),
            input_tokens=1000 * (calls + 1),
            output_tokens=50 * (calls + 1),
            num_turns=calls + 1,
            stop=self.stop,
            error=None if self.stop == "completed" else self.stop,
            messages=[reply],
        )
