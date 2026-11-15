"""Failure taxonomy for the search agent.

Classification is deterministic and reads only the trace plus gold labels of the
split being diagnosed. It is run on DEV only; SELECTION and SEALED case-level
results never reach the proposer.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Literal

from hel.adapters.search.index import load_index
from hel.adapters.search.policies import CONSTRAINTS, FALLBACK, RETRIEVAL, REWRITE, ROUTING
from hel.core.types import Failure, ScoredRun, Span
from hel.core.util import short_id

TAXONOMY: dict[str, str] = {
    "runtime_error": "the agent raised or produced no output",
    "budget_exceeded": "tool-call or cost budget was exhausted",
    "tool_denied": "the agent attempted a denied (write) tool",
    "no_results": "the search returned nothing",
    "constraint_lost": "a negative constraint was ignored; a forbidden item was returned",
    "vocabulary_gap": "a query term is unknown to the catalog and the target was never retrieved",
    "retrieval_miss": "relevant items never entered the candidate pool",
    "category_collapse": "one category crowded relevant candidates out of the top results",
    "ranking_miss": "relevant items were retrieved but ranked below the cut-off",
}

ARTIFACT_HINTS: dict[str, list[str]] = {
    "constraint_lost": [CONSTRAINTS],
    "vocabulary_gap": [REWRITE],
    "retrieval_miss": [REWRITE, FALLBACK],
    "category_collapse": [ROUTING, REWRITE],
    "ranking_miss": [RETRIEVAL, ROUTING],
    "no_results": [REWRITE, FALLBACK],
    "budget_exceeded": [FALLBACK],
}

Severity = Literal["low", "medium", "high", "critical"]


def diagnose(scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
    task, run, score = scored.task, scored.run, scored.score
    if score.success:
        return None
    index = load_index(str(fixture_dir.resolve()))
    titles = {p["id"]: p["title"] for p in index.products}
    evidence: dict[str, Any] = {"query": task.query, "task_category": task.category}
    severity: Severity = "high" if task.critical else "medium"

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

    if run.status != "ok" or run.output is None:
        category = run.status if run.status in TAXONOMY else "runtime_error"
        evidence["error"] = run.error
        return failure(category, f"run ended with status {run.status}")

    results = run.output.results
    tool_spans = [s for s in spans if s.operation == "tool.call" and isinstance(s.output, dict)]
    pool: dict[str, dict[str, Any]] = {}
    doc_freq: dict[str, int] = {}
    for span in tool_spans:
        for item in span.output.get("results", []):
            pool.setdefault(item["id"], item)
        doc_freq.update(span.output.get("term_doc_freq", {}))
    rewrite = next((s for s in spans if s.operation == "query.rewrite"), None)
    query_tokens = list(rewrite.input["tokens"]) if rewrite and rewrite.input else []

    returned = set(results)
    missed = [g for g in task.relevant_groups if not returned & set(g)]
    missed_in_pool = [g for g in missed if set(g) & set(pool)]
    missed_out_of_pool = [g for g in missed if not set(g) & set(pool)]
    unknown = [t for t in query_tokens if doc_freq.get(t, 0) == 0]
    categories = Counter(run.output.metadata.get("categories", []))
    evidence.update(
        {
            "query_tokens": query_tokens,
            "unknown_terms": unknown,
            "route": run.output.metadata.get("route"),
            "returned": [
                {"id": pid, "title": titles.get(pid, "?"), "category": pool[pid]["category"]}
                for pid in results
                if pid in pool
            ],
            "missed_groups": [
                {"in_pool": bool(set(g) & set(pool)), "titles": [titles[p] for p in g[:3]]}
                for g in missed
            ],
            "recall": score.recall,
        }
    )

    if not results:
        return failure("no_results", "search returned no candidates")
    if score.forbidden_hits:
        severity = "high"
        evidence["forbidden_returned"] = [titles[p] for p in results if p in set(task.forbidden)]
        return failure("constraint_lost", "a forbidden item was returned despite a constraint")
    if missed_out_of_pool and unknown and score.hit_groups == 0:
        return failure("vocabulary_gap", f"unknown query terms {unknown}; target never retrieved")
    dominant_share = max(categories.values()) / max(1, len(results)) if categories else 0.0
    if missed_in_pool and dominant_share >= 0.6 and len(task.relevant_groups) > 1:
        return failure("category_collapse", "one category dominates the top results")
    if missed_out_of_pool:
        return failure("retrieval_miss", "relevant items never entered the candidate pool")
    return failure("ranking_miss", "relevant items were retrieved but ranked too low")
