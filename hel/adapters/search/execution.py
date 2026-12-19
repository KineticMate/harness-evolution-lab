"""Pure planning and merge helpers for bounded multi-query retrieval."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from hel.adapters.search.intent_segments import segment
from hel.adapters.search.policies import ExecutionPolicy


def _bounded(parts: list[str], calls: int) -> list[str]:
    """Keep every part while coalescing an over-budget plan contiguously."""
    if len(parts) <= calls:
        return parts
    return [
        " ".join(parts[index * len(parts) // calls : (index + 1) * len(parts) // calls])
        for index in range(calls)
    ]


def plan_queries(query: str, policy: ExecutionPolicy) -> list[str]:
    """Return at most ``calls`` generic, lossless query fragments.

    This deliberately only knows punctuation and ordinary conjunctions.  It does
    not inspect task labels, catalog fields, or learned task-specific markers.
    """
    if policy.part_limit < 2:
        return [query]
    if policy.split in ("intent", "catalog"):
        return segment(query, policy.part_limit)
    if policy.split == "clauses":
        parts = re.split(
            r"\s*(?:,\s*(?:and|or)\b|\b(?:and|or)\b|[,;/+&])\s*",
            query,
            flags=re.IGNORECASE,
        )
    elif policy.split == "punctuation":
        # Keep a conjunction after punctuation in its following fragment: it is
        # useful evidence that this is a deliberately simple competing control.
        parts = re.split(r"[,;:!?]+", query)
    else:
        tokens = query.split()
        if not tokens:
            return []
        count = min(policy.part_limit, len(tokens))
        return [
            " ".join(tokens[index * len(tokens) // count : (index + 1) * len(tokens) // count])
            for index in range(count)
        ]
    return _bounded([part.strip() for part in parts if part.strip()], policy.part_limit)


def merge_results(
    result_sets: Sequence[Sequence[dict[str, Any]]], merge: str, limit: int = 5
) -> list[dict[str, Any]]:
    """Merge ranked result lists into unique items without inventing metadata."""
    if merge == "round_robin":
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for rank in range(max((len(items) for items in result_sets), default=0)):
            for items in result_sets:
                if rank < len(items) and (item_id := str(items[rank]["id"])) not in seen:
                    seen.add(item_id)
                    merged.append(items[rank])
                    if len(merged) == limit:
                        return merged
        return merged

    aggregated: dict[str, tuple[dict[str, Any], float]] = {}
    for items in result_sets:
        for rank, item in enumerate(items, start=1):
            item_id = str(item["id"])
            value = float(item.get("score", 0.0)) if merge == "score" else 1.0 / (60 + rank)
            prior = aggregated.get(item_id)
            if prior is None:
                aggregated[item_id] = (item, value)
            else:
                # Score retains the metadata from the strongest original result;
                # RRF retains the first occurrence while accumulating its votes.
                winner = item if merge == "score" and value > prior[1] else prior[0]
                aggregated[item_id] = (winner, prior[1] + value)
    return [
        item
        for _item_id, (item, _value) in sorted(
            aggregated.items(), key=lambda pair: (-pair[1][1], pair[0])
        )[:limit]
    ]
