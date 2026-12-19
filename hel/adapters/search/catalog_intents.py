"""Look for unsupported joins between well-attested product phrases.

Evidence comes from product titles and category membership. No queries or
judgments are fitted. Preserve surface forms when taking contiguous slices.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import cache

from hel.adapters.search.text import is_dimension, raw_tokens, tokenize


def infer_parts(query: str, budget: int, documents: Callable[[str], frozenset[int]]) -> list[str]:
    """Conservative segment search for unmarked requests, bounded to 16 tokens."""
    words = list(re.finditer(r"\S+", query))
    if (
        budget < 2
        or not 4 <= len(words) <= 16
        or set(raw_tokens(query))
        & {"no", "not", "except", "exclude", "without", "excluding", "or", "versus", "vs"}
    ):
        return [query]
    features = [tokenize(w.group()) for w in words]
    if any(is_dimension(token) or token.isnumeric() for field in features for token in field):
        return [query]

    @cache
    def support(i: int, j: int) -> int:
        terms = {term for field in features[i:j] for term in field}
        if not terms:
            return 0
        postings = sorted((documents(t) for t in terms), key=len)
        return len(postings[0].intersection(*postings[1:]))

    @cache
    def best(i: int, left: int) -> tuple[float, tuple[int, ...]]:
        n = len(words)
        tail = support(i, n)
        if tail:
            return 1.0, (n,)
        choice: tuple[float, tuple[int, ...]] = (0.0, ())
        if left <= 1:
            return choice
        for j in range(i + 2, n - 1):
            # Require positive evidence on both sides and no co-occurrence
            # across a boundary. Never strip qualifiers from a leading noun.
            if not features[j - 1] or not features[j] or support(j - 1, j + 1):
                continue
            if len({t for field in features[i:j] for t in field}) < 2 or support(i, j) < 2:
                continue
            quality, ends = best(j, left - 1)
            if not ends or len({t for field in features[j : ends[0]] for t in field}) < 2:
                continue
            if support(j, ends[0]) < 2:
                continue
            score = quality - 0.1 + min(support(i, j), 50) / 1000
            if score > choice[0]:
                choice = (score, (j, *ends))
        return choice

    _, cuts = best(0, budget)
    if len(cuts) < 2:
        return [query]
    return [
        query[words[i].start() : words[j - 1].end()]
        for i, j in zip((0, *cuts[:-1]), cuts, strict=True)
    ]
