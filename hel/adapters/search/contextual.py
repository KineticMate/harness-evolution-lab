"""Context-sensitive admission for individual query-rewrite expansions."""

from __future__ import annotations

import re
from typing import Literal

from hel.adapters.search.text import tokenize

ContextMode = Literal["always", "focused", "sparse"]

# These delimiters describe query structure rather than any product vocabulary.
_CLAUSE_BOUNDARY = re.compile(r"[,;:]|\b(?:and|or)\b", re.IGNORECASE)


def _pieces(values: list[str]) -> set[str]:
    """Normalize policy values with the same rules as a query."""
    return {term for value in values for term in tokenize(value)}


def allow_expansion(
    query: str,
    tokens: list[str],
    trigger: str,
    expansions: list[str],
    mode: ContextMode,
) -> bool:
    """Whether one trigger may add its expansion terms to ``tokens``.

    Focused mode protects other intents in compound queries. A single
    short request can still use its learned vocabulary. When several
    clauses contain the trigger, use the narrowest support. Sparse mode
    always requires local support and permits at most one novel term.
    ``always`` keeps the legacy unconditional rewrite behavior.
    """
    if mode == "always":
        return True
    if mode not in {"focused", "sparse"}:
        raise ValueError(f"unknown context mode: {mode!r}")

    present = {token for token in tokens if token}
    trigger_terms = {trigger}
    added = _pieces(expansions).difference(present)
    if not added:
        return True

    clauses = [set(tokenize(c)) for c in _CLAUSE_BOUNDARY.split(query)]
    clauses = [c for c in clauses if c]
    if mode == "focused" and len(clauses) <= 1:
        return True
    support = [len(c - trigger_terms) for c in clauses if trigger in c]
    budget = min(support, default=len(present - trigger_terms))
    if mode == "sparse":
        budget = min(budget, 1)
    return len(added) <= budget
