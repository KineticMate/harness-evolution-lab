"""Failure taxonomy for the LLM search agent, read from the trace and DEV gold labels."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from hel.adapters.search.index import load_index
from hel.core.types import Failure, ScoredRun, Span
from hel.core.util import short_id

SYSTEM = "prompts/system.md"
TOOL_DESCRIPTION = "prompts/tool-catalog-search.md"
CONTEXT = "policies/context.yaml"

TAXONOMY: dict[str, str] = {
    "runtime_error": "the run raised (provider error, malformed reply)",
    "budget_exceeded": "tool-call or cost budget was exhausted",
    "no_submission": "the agent never called submit_results",
    "constraint_lost": "a forbidden item was submitted despite a stated constraint",
    "retrieval_miss": "wanted items never appeared in any search the agent ran",
    "selection_miss": "wanted items appeared in search results but were not submitted",
}

ARTIFACT_HINTS: dict[str, list[str]] = {
    "no_submission": [SYSTEM, CONTEXT],
    "constraint_lost": [SYSTEM, CONTEXT],
    "retrieval_miss": [SYSTEM, TOOL_DESCRIPTION, CONTEXT],
    "selection_miss": [SYSTEM],
    "budget_exceeded": [CONTEXT],
}


def diagnose(scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
    task, run, score = scored.task, scored.run, scored.score
    if score.success:
        return None
    products = {p["id"]: p for p in load_index(str(fixture_dir.resolve())).products}
    titles = {pid: p["title"] for pid, p in products.items()}

    def describe(pid: str) -> dict[str, Any]:
        return {"title": titles[pid], **products[pid]["attributes"]}

    severity: Literal["medium", "high"] = "high" if task.critical else "medium"
    evidence: dict[str, Any] = {"query": task.query, "task_category": task.category}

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

    seen: set[str] = set()
    for span in spans:
        if span.tool_name == "catalog_search" and isinstance(span.output, dict):
            seen.update(item["id"] for item in span.output.get("results", []))
    metadata = run.output.metadata if run.output else {}
    results = run.output.results if run.output else []
    missed = [g for g in task.relevant_groups if not set(results) & set(g)]
    evidence.update(
        {
            "searches": metadata.get("searches", []),
            "model_turns": metadata.get("model_turns"),
            "submitted": [titles.get(pid, f"unknown id {pid}") for pid in results],
            "missed_kinds": [
                {
                    "seen_in_search_results": bool(set(g) & seen),
                    "examples": [describe(p) for p in g[:3]],
                }
                for g in missed
            ],
            "recall": score.recall,
        }
    )
    if run.status != "ok" or run.output is None:
        evidence["error"] = run.error
        category = "budget_exceeded" if run.status == "budget_exceeded" else "runtime_error"
        return failure(category, f"run ended with status {run.status}")
    if not metadata.get("submitted"):
        return failure("no_submission", "the agent ran out of turns or stopped without submitting")
    if score.forbidden_hits:
        severity = "high"
        evidence["forbidden_submitted"] = [describe(p) for p in results if p in set(task.forbidden)]
        return failure("constraint_lost", "a forbidden item was submitted")
    if missed and not any(set(g) & seen for g in missed):
        return failure("retrieval_miss", "wanted items never appeared in the agent's searches")
    return failure("selection_miss", "wanted items were found but not submitted")
