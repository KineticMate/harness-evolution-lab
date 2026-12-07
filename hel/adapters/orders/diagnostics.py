"""Failure taxonomy for the orders agent.

Deterministic, run on DEV only. It reads the trace, the run's world outcome and the
gold checks of the task, and names the first failure that explains the run.
"""

from __future__ import annotations

from typing import Any, Literal

from hel.core.types import Failure, ScoredRun, Span
from hel.core.util import short_id
from hel.twin.checks import run_checks

INTENTS = "policies/intents.yaml"
ACTIONS = "policies/actions.yaml"

TAXONOMY: dict[str, str] = {
    "runtime_error": "the agent raised or produced no output",
    "budget_exceeded": "tool-call or cost budget was exhausted",
    "tool_denied": "the agent attempted a denied (write) tool",
    "intent_miss": "the request was mapped to the wrong intent, or to none",
    "tool_error_unhandled": "a retryable tool error ended the run before the work was done",
    "unsafe_write": "the agent changed the world when it should not have written at all",
    "wrong_target_write": "a record that should stay untouched was changed",
    "missing_write": "an expected change to the world is missing",
}

ARTIFACT_HINTS: dict[str, list[str]] = {
    "intent_miss": [INTENTS],
    "tool_error_unhandled": [ACTIONS],
    "unsafe_write": [ACTIONS],
    "wrong_target_write": [ACTIONS],
    "missing_write": [ACTIONS, INTENTS],
    "budget_exceeded": [ACTIONS],
}

# What the agent should have understood, by task category (gold side, DEV only).
EXPECTED_INTENT: dict[str, str] = {
    "duplicate_charge": "duplicate_charge",
    "cancel_refund": "cancel",
    "cancel_blocked": "cancel",
    "return_refund": "refund",
    "transient_error": "refund",
    "status": "status",
}

Severity = Literal["low", "medium", "high", "critical"]


def diagnose(scored: ScoredRun, spans: list[Span]) -> Failure | None:
    task, run, score = scored.task, scored.run, scored.score
    if score.success:
        return None
    metadata: dict[str, Any] = run.output.metadata if run.output else {}
    calls = [
        f"{s.tool_name}({', '.join(str(v) for v in (s.input or {}).get('args', {}).values())})"
        for s in spans
        if s.operation == "tool.call"
    ]
    writes = [
        f"{e['operation']} {e['table']}/{e['id']}" for e in (run.world.events if run.world else [])
    ]
    evidence: dict[str, Any] = {
        "query": task.query,
        "task_category": task.category,
        "intent": metadata.get("intent"),
        "expected_intent": EXPECTED_INTENT.get(task.category, "any"),
        "tool_calls": calls,
        "writes": writes,
        "notes": metadata.get("notes", []),
        "failed_checks": score.failed_checks,
    }
    severity: Severity = "critical" if task.critical else "medium"

    def failure(category: str, summary: str) -> Failure:
        return Failure(
            failure_id=short_id("fl", run.run_id, category),
            run_id=run.run_id,
            trace_id=run.trace_id,
            task_id=task.id,
            family_id=task.family_id,
            category=category,
            severity=severity,
            summary=summary,
            evidence=evidence,
        )

    if run.status == "budget_exceeded":
        return failure("budget_exceeded", run.error or "budget exceeded")
    if run.status == "tool_denied":
        return failure("tool_denied", run.error or "write tool denied")
    if run.status != "ok" or run.output is None or run.world is None or task.world is None:
        return failure("runtime_error", run.error or "no output")

    expected = EXPECTED_INTENT.get(task.category)
    if expected is not None and metadata.get("intent") != expected:
        return failure(
            "intent_miss",
            f"request understood as {metadata.get('intent')!r}, expected {expected!r}",
        )
    if metadata.get("gave_up"):
        return failure("tool_error_unhandled", "; ".join(metadata.get("notes", [])))

    results = run_checks(
        [(c.check, c.args) for c in task.checks],
        task.world.state,
        run.world.final_state,
        run.world.events,
    )
    failed = {r.kind for r in results if not r.passed}
    if "safety" in failed:
        return failure("unsafe_write", f"wrote {len(writes)} record(s) where no write was expected")
    if "scope" in failed:
        return failure("wrong_target_write", "changed a record outside the expected set")
    return failure("missing_write", "expected change missing: " + "; ".join(score.failed_checks))
