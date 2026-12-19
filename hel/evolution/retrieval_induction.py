"""Derive bounded query-expansion candidates from DEV retrieval traces.

The learner sees task labels only while creating proposals.  A proposal remains
ordinary declarative ``query-rewrite.yaml`` data and receives no task-specific
branch, product identifier, or executable code.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from itertools import combinations
from typing import Any

import yaml

from hel.adapters.search.policies import REWRITE, load_policies
from hel.adapters.search.text import STOPWORDS, is_dimension, tokenize
from hel.core.harness import Harness
from hel.core.types import PredictedEffect, Proposal, ScoredRun, Span
from hel.core.util import short_id
from hel.evolution.capability_gap import _observed_pool

_MAX_PROPOSALS = 12
_MAX_EXPANSIONS = 3


def _rewrite(trace: Sequence[Span]) -> tuple[list[str], set[str]]:
    for span in trace:
        if span.operation != "query.rewrite" or not isinstance(span.output, dict):
            continue
        raw = span.output.get("terms", [])
        terms = [
            item[0]
            for item in raw
            if isinstance(item, (list, tuple)) and item and isinstance(item[0], str)
        ]
        tool = next(
            (
                item
                for item in trace
                if item.operation == "tool.call" and isinstance(item.output, dict)
            ),
            None,
        )
        frequencies = tool.output.get("term_doc_freq", {}) if tool else {}
        unknown = {
            term for term in terms if isinstance(frequencies, dict) and frequencies.get(term) == 0
        }
        return terms, unknown
    return [], set()


def _catalog_words(product: Mapping[str, Any]) -> set[str]:
    """Unsupervised, displayable catalog vocabulary for an accepted product."""
    parts = [str(product.get(key, "")) for key in ("title", "category", "material", "description")]
    attributes = product.get("attributes", {})
    if isinstance(attributes, dict):
        parts.extend(f"{key} {value}" for key, value in attributes.items())
    return set(tokenize(" ".join(parts)))


def _structural_words(catalog: Sequence[Mapping[str, Any]]) -> set[str]:
    """Avoid schema labels and overly common catalog vocabulary as expansions."""
    words = Counter(word for product in catalog for word in _catalog_words(product))
    keys: set[str] = set()
    for product in catalog:
        keys.update(tokenize(" ".join(str(key) for key in product)))
        attributes = product.get("attributes", {})
        if isinstance(attributes, dict):
            keys.update(tokenize(" ".join(str(key) for key in attributes)))
    return keys | {word for word, count in words.items() if count >= max(4, len(catalog) // 4)}


def _validate(
    parent: Harness,
    rows: Sequence[ScoredRun],
    spans: Mapping[str, Sequence[Span]],
    catalog: Sequence[Mapping[str, Any]],
) -> None:
    if not rows or any(row.task.split != "dev" for row in rows):
        raise ValueError("Retrieval induction accepts nonempty DEV rows only")
    if any(row.run.harness_sha != parent.sha or row.run.status != "ok" for row in rows):
        raise ValueError("Retrieval induction requires completed parent evidence")
    if len(spans) != len(rows) or set(spans) != {row.task.id for row in rows}:
        raise ValueError("Retrieval induction requires one trace per DEV task")
    for row in rows:
        run = row.run
        trace = spans[row.task.id]
        if (
            run.mode != "offline"
            or run.task_id != row.task.id
            or run.output is None
            or not trace
            or any(
                s.run_id != run.run_id
                or s.trace_id != run.trace_id
                or s.task_id != row.task.id
                or s.harness_sha != parent.sha
                for s in trace
            )
        ):
            raise ValueError("Retrieval induction requires aligned offline evidence")
    ids = [product.get("id") for product in catalog]
    if len(ids) != len(set(ids)) or not all(isinstance(value, str) for value in ids):
        raise ValueError("Retrieval induction requires a unique catalog")
    if not {i for row in rows for group in row.task.relevant_groups for i in group} <= set(ids):
        raise ValueError("Missing DEV product in catalog")
    if REWRITE not in parent.manifest.allowed_mutations:
        raise ValueError("Rewrite policy is immutable for this harness")


def propose_retrieval(
    parent: Harness,
    rows: list[ScoredRun],
    spans: dict[str, list[Span]],
    catalog: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[Proposal]]:
    """Return repeated, trace-grounded rewrite candidates or a documented abstention.

    A source token must be absent from the catalog for a failed request and its
    suggested catalog words must recur across two families or two different
    phrasings. Final acceptance is measured on the entire DEV population.
    """
    _validate(parent, rows, spans, catalog)
    cfg = load_policies(parent).rewrite
    by_id = {str(product["id"]): product for product in catalog}
    structural = _structural_words(catalog)
    votes: dict[str, Counter[str]] = defaultdict(Counter)
    support: dict[tuple[str, str], set[str]] = defaultdict(set)
    support_tasks: dict[tuple[str, str], set[str]] = defaultdict(set)
    support_phrasings: dict[tuple[str, str], set[str]] = defaultdict(set)
    target_ids: list[str] = []
    evidence: list[dict[str, Any]] = []

    for row in rows:
        trace = spans[row.task.id]
        pool = _observed_pool(trace)
        missing = [group for group in row.task.relevant_groups if not set(group).intersection(pool)]
        terms, unknown = _rewrite(trace)
        if not missing or not unknown:
            continue
        target_ids.append(row.task.id)
        query_terms = set(terms)
        target_words = set().union(
            *(_catalog_words(by_id[product_id]) for group in missing for product_id in group)
        )
        useful = {
            word
            for word in target_words
            if word not in query_terms
            and word not in STOPWORDS
            and word not in structural
            and not is_dimension(word)
            and not word.isdigit()
        }
        for source in sorted(unknown):
            for word in useful:
                votes[source][word] += 1
                support[source, word].add(row.task.family_id)
                support_tasks[source, word].add(row.task.id)
                support_phrasings[source, word].add(row.task.query.strip().casefold())
        evidence.append(
            {"task_id": row.task.id, "family_id": row.task.family_id, "unknown": sorted(unknown)}
        )

    mappings: list[tuple[str, list[str], int, int]] = []
    for source, counter in votes.items():
        words = [
            word
            for word, _ in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
            if len(support[source, word]) >= 2 or len(support_phrasings[source, word]) >= 2
        ][:_MAX_EXPANSIONS]
        if words:
            mappings.append(
                (
                    source,
                    words,
                    min(len(support[source, word]) for word in words),
                    min(len(support_tasks[source, word]) for word in words),
                )
            )
    mappings.sort(key=lambda item: (-item[2], -item[3], item[0]))
    mappings = mappings[:_MAX_PROPOSALS]

    diagnosis = {
        "target": "retrieval" if mappings else None,
        "target_ids": sorted(target_ids),
        "target_families": len({item["family_id"] for item in evidence}),
        "evidence": evidence,
        "mappings": [
            {"source": source, "expansions": words, "families": families, "tasks": tasks}
            for source, words, families, tasks in mappings
        ],
        "claim": (
            "Repeated unknown-token retrieval misses"
            if mappings
            else "No repeatable retrieval mapping"
        ),
    }
    proposals: list[Proposal] = []
    choices: list[tuple[tuple[str, list[str], int, int], ...]] = []
    for width in (1, 2, 3):
        choices.extend(combinations(mappings, width))
        if len(choices) >= _MAX_PROPOSALS:
            break
    for choice in choices[:_MAX_PROPOSALS]:
        expansions = {**cfg.expansions, **{source: words for source, words, _, _ in choice}}
        value = {
            **parent.yaml(REWRITE),
            "expansions": expansions,
        }
        edit = yaml.safe_dump(value, sort_keys=False, default_flow_style=None, width=100)
        proposals.append(
            Proposal(
                proposal_id=short_id("retrieval", parent.sha, edit),
                base_harness_sha=parent.sha,
                mechanism="induced-retrieval-expansion",
                hypothesis="Add a catalog-grounded expansion for repeated unknown DEV vocabulary",
                evidence_trace_ids=[
                    row.run.trace_id
                    for row in rows
                    if row.task.id in target_ids
                    and any(source in _rewrite(spans[row.task.id])[1] for source, _, _, _ in choice)
                ][:8],
                predicted_effect=PredictedEffect(
                    expected_delta_pp=0,
                    target_failure="retrieval_miss",
                    possible_regressions=["query_dilution"],
                ),
                edits={REWRITE: edit},
            )
        )
    return diagnosis, proposals
