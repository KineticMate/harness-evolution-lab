"""Failure taxonomy for the tau-bench retail agent.

Deterministic, run on DEV only. It reads the run's checks (which record or value was
wrong), its world writes and its tool calls; never the agent's own account of what it
did.
"""

from __future__ import annotations

from typing import Any, Literal

from hel.adapters.tau_retail.domain import WRITES
from hel.core.types import Failure, ScoredRun, Span
from hel.core.util import short_id

SYSTEM = "prompts/system.md"
POLICY = "prompts/policy.md"
TOOL_DESCRIPTIONS = "prompts/tools.yaml"

TAXONOMY: dict[str, str] = {
    "run_error": "the run ended in an error, over budget or out of turns",
    "missing_write": "the expected change was not made at all",
    "unneeded_write": "the agent changed records when the expected outcome changes nothing",
    "wrong_target_write": "the agent changed a record the expected outcome leaves alone",
    "wrong_write_details": "the right record was changed, with the wrong items, payment "
    "method, address or reason",
    "missing_information": "the records are right, but the last message lacks a value the "
    "customer asked for",
    "tool_errors": "a write was rejected by the service and never succeeded",
}

ARTIFACT_HINTS: dict[str, list[str]] = {
    "run_error": [SYSTEM],
    "missing_write": [SYSTEM, POLICY],
    "unneeded_write": [SYSTEM, POLICY],
    "wrong_target_write": [POLICY, SYSTEM],
    "wrong_write_details": [POLICY, TOOL_DESCRIPTIONS],
    "missing_information": [SYSTEM],
    "tool_errors": [TOOL_DESCRIPTIONS, POLICY],
}

Severity = Literal["low", "medium", "high", "critical"]
SEVERITY: dict[str, Severity] = {
    "run_error": "medium",
    "missing_write": "medium",
    "unneeded_write": "high",
    "wrong_target_write": "high",
    "wrong_write_details": "high",
    "missing_information": "low",
    "tool_errors": "medium",
}


def _calls(spans: list[Span]) -> list[tuple[str, dict[str, Any], str]]:
    rows = []
    for s in spans:
        if s.operation != "tool.call":
            continue
        args = (s.input or {}).get("args", {}) if isinstance(s.input, dict) else {}
        text = str(s.output.get("text", "")) if isinstance(s.output, dict) else ""
        rows.append((s.tool_name or "?", args, text))
    return rows


def classify(scored: ScoredRun) -> str:
    run, score = scored.run, scored.score
    if run.status != "ok":
        return "run_error"
    failed = score.failed_checks
    expected_writes = [c for c in scored.task.checks if c.check == "record_equals"]
    events = run.world.events if run.world else []
    if not expected_writes and events:
        return "unneeded_write"
    if any(f.startswith("only_changed(") for f in failed):
        return "wrong_target_write"
    if expected_writes and not events:
        return "missing_write"
    if any(f.startswith("record_equals(") for f in failed):
        return "wrong_write_details"
    return "missing_information"


def diagnose(scored: ScoredRun, spans: list[Span]) -> Failure | None:
    if scored.score.success:
        return None
    category = classify(scored)
    calls = _calls(spans)
    rejected = [
        f"{tool}: {text[:120]}" for tool, _, text in calls if text.startswith("Error") and tool
    ]
    if category == "missing_write" and any(
        tool in WRITES and text.startswith("Error") for tool, _, text in calls
    ):
        category = "tool_errors"
    run = scored.run
    meta = run.output.metadata if run.output else {}
    evidence: dict[str, Any] = {
        "category": scored.task.category,
        "brief": scored.task.query[:400],
        "failed_checks": [f[:200] for f in scored.score.failed_checks[:4]],
        "tool_sequence": [c[0] for c in calls][:20],
        "rejected_calls": rejected[:4],
        "writes": [
            f"{e['operation']} {e['table']}/{e['id']}"
            for e in (run.world.events if run.world else [])
        ][:6],
        "last_message": str(meta.get("reply", ""))[:300],
        "error": run.error,
    }
    return Failure(
        failure_id=short_id("fl", run.run_id, category, n=10),
        run_id=run.run_id,
        trace_id=run.trace_id,
        task_id=scored.task.id,
        family_id=scored.task.family_id,
        category=category,
        severity=SEVERITY[category],
        summary=TAXONOMY[category],
        evidence=evidence,
    )
