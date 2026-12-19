"""Bounded fusion for segmented catalog searches.

The helper treats tool rankings as the only retrieval evidence.  It does not
inspect task identifiers, product families, or evaluation labels: each planned
fragment keeps one unique hit, then the remaining visible positions are filled
from the strongest normalized runtime scores.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any


def _item_id(item: dict[str, Any]) -> str | None:
    """Return a stable deduplication key without assuming a concrete schema."""
    value = item.get("id")
    if value is None:
        return None
    return str(value)


def _score(item: dict[str, Any]) -> float:
    """Read a finite runtime score; malformed scores are weak, not fatal."""
    try:
        value = float(item.get("score", 0.0))
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) else 0.0


def _ranked_unique(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the tool's ordering while removing duplicate or unusable rows."""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in items:
        item_id = _item_id(item)
        if item_id is not None and item_id not in seen:
            seen.add(item_id)
            unique.append(item)
    return unique


def _confidence(items: Sequence[dict[str, Any]]) -> list[float]:
    """Make scores comparable only within the list that produced them.

    BM25-like scores commonly differ between a short fragment and the original
    combined query.  Normalising to a list's best observed score preserves that
    ranking evidence without pretending those raw magnitudes are comparable.
    Rank remains a conservative fallback for score-less result sources.
    """
    best = max((_score(item) for item in items), default=0.0)
    return [
        0.75 * (_score(item) / best if best > 0.0 else 0.0) + 0.25 / (rank + 1)
        for rank, item in enumerate(items)
    ]


def protected_merge(
    parts: list[str],
    result_sets: list[list[dict[str, Any]]],
    original: list[dict[str, Any]],
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Fuse up to four fragment rankings and an optional full-query ranking.

    One unique leading result from every non-empty fragment is protected before
    scoring the spare positions.  The original-query lookup is optional: an
    empty list simply means no extra lookup was made.  Duplicates never consume
    a visible slot and the returned dictionaries are always taken unchanged
    from a runtime result list.
    """
    if limit <= 0:
        return []

    # The planner has at most four fragments.  Zip defensively so a malformed
    # caller cannot assign results to a fragment that was never planned.
    fragment_sets = [
        _ranked_unique(items) for _part, items in zip(parts[:4], result_sets[:4], strict=False)
    ]
    combined = _ranked_unique(original)

    merged: list[dict[str, Any]] = []
    selected: set[str] = set()

    # Coverage is the invariant: a successful fragment must not disappear just
    # because the full query happened to rank another product more highly.
    for items in fragment_sets:
        for item in items:
            item_id = _item_id(item)
            assert item_id is not None  # established by _ranked_unique
            if item_id not in selected:
                selected.add(item_id)
                merged.append(item)
                break
        if len(merged) == limit:
            return merged

    candidates: list[tuple[float, int, int, str, dict[str, Any]]] = []
    # Source order makes exact ties reproducible.  A small original-query bonus
    # only resolves close normalized evidence; it cannot displace protected
    # fragment hits and avoids losing a broadly relevant combined-query result.
    sources = [*fragment_sets, combined]
    original_index = len(fragment_sets)
    for source_index, items in enumerate(sources):
        for rank, (item, confidence) in enumerate(zip(items, _confidence(items), strict=True)):
            item_id = _item_id(item)
            assert item_id is not None
            if item_id in selected:
                continue
            source_bonus = 0.04 if source_index == original_index else 0.0
            candidates.append((confidence + source_bonus, source_index, rank, item_id, item))

    # Higher confidence wins.  Source and observed rank break ties before the
    # opaque ID, so IDs never act as relevance evidence.
    candidates.sort(key=lambda row: (-row[0], row[1], row[2], row[3]))
    for _confidence_value, _source, _rank, item_id, item in candidates:
        if item_id in selected:
            continue
        selected.add(item_id)
        merged.append(item)
        if len(merged) == limit:
            break
    return merged
