"""Query-led, deterministic ranking for explicitly compound searches.

The ranker deliberately does not learn product families, labels, or identifiers.
It only uses lexical overlap between clauses in the query and values returned by
the catalog.  Queries without an explicit compound separator are returned in
their incoming order, so ordinary retrieval keeps its established identity.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, Literal

from hel.adapters.search.text import tokenize

IntentRanking = Literal["off", "coverage"]

# These are grammatical separators, rather than catalog or task vocabulary.
_CLAUSE_SEPARATOR = re.compile(r"\s*(?:,\s*(?:and|or)\b|\b(?:and|or)\b|[,;/+&])\s*", re.IGNORECASE)


def _clauses(query: str) -> list[frozenset[str]]:
    """Return meaningful lexical clauses from an explicitly compound query."""
    parts = _CLAUSE_SEPARATOR.split(query)
    if len(parts) < 2:
        return []
    clauses = [frozenset(tokenize(part)) for part in parts]
    # Empty fragments (for example a trailing comma) make the structure ambiguous.
    if any(not clause for clause in clauses):
        return []
    return clauses


def _strings(value: Any) -> Iterable[str]:
    """Yield textual catalog values without relying on a particular item schema."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _strings(nested)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for nested in value:
            yield from _strings(nested)


def _evidence(item: dict[str, Any], terms: set[str]) -> set[str]:
    # Only product metadata can support a match. IDs and tool scores are opaque.
    text = " ".join(_strings({k: v for k, v in item.items() if k not in {"id", "score"}}))
    return terms.intersection(tokenize(text))


def rank_intents(
    query: str, items: list[dict[str, Any]], mode: IntentRanking, top_k: int
) -> list[dict[str, Any]]:
    """Order compound-query results for conservative intent coverage.

    The return value is always a permutation of ``items``. ``top_k`` bounds the
    diversity objective to the visible surface, while retaining the full pool for
    later stages that may need it.
    """
    if mode == "off" or len(items) < 2 or top_k < 1:
        return items
    clauses = _clauses(query)
    if len(clauses) < 2:
        return items
    terms = set().union(*clauses)
    ranked = [(item, _evidence(item, terms)) for item in items]
    visible = min(top_k, len(ranked))
    for candidate_index in range(visible, len(ranked)):
        head = ranked[:visible]
        represented = set().union(*(tokens for _, tokens in head))
        candidate = ranked[candidate_index][1]
        if not any(clause.isdisjoint(represented) and clause & candidate for clause in clauses):
            continue

        # A shared adjective alone does not make two items interchangeable.
        # Preserve every represented query token, including exact dimensions.
        redundant = [
            i
            for i, (_, tokens) in enumerate(head)
            if tokens <= candidate.union(*(other for j, (_, other) in enumerate(head) if i != j))
        ]
        if not redundant:
            continue

        # Prefer replacing an ungrounded row; otherwise retain the earlier,
        # higher-ranked duplicate.
        replacement = min(
            redundant,
            key=lambda index: (
                bool(head[index][1]),
                len(head[index][1]),
                -index,
            ),
        )
        ranked[replacement], ranked[candidate_index] = (
            ranked[candidate_index],
            ranked[replacement],
        )
    return [item for item, _ in ranked]
