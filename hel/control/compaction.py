"""Deterministic token-aware context compaction with required-ID preservation (P46.1).

Keeps oversized tool outputs inside a declared character/token budget without
silently dropping critical identifiers (e.g. ``order_id``, ``idempotency_key``,
``ticket_id``). Frozen ``hel/runtime/context.py`` is intentionally left untouched.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

TokenCounter = Callable[[str], int]
PhaseBoundary = Literal["post_explore", "pre_write", "milestone", "manual"]


class CompactionIntegrityError(ValueError):
    """Raised when a required identifier cannot be preserved within the budget."""


def default_token_counter(text: str) -> int:
    """Deterministic offline token estimate (~4 chars/token) when no tokenizer is injected."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


@dataclass(frozen=True)
class CompactionPolicy:
    """Explicit budget and trigger thresholds for phase-boundary compaction."""

    max_chars: int = 4_000
    max_tokens: int = 1_000
    trigger_ratio: float = 0.8
    max_list_items: int = 12
    keep_head_items: int = 3
    keep_tail_items: int = 2

    def __post_init__(self) -> None:
        if self.max_chars < 64:
            raise ValueError("max_chars must be at least 64")
        if self.max_tokens < 16:
            raise ValueError("max_tokens must be at least 16")
        if not 0.1 <= self.trigger_ratio <= 1.0:
            raise ValueError("trigger_ratio must be in [0.1, 1.0]")
        if self.max_list_items < 1 or self.keep_head_items < 0 or self.keep_tail_items < 0:
            raise ValueError("list compaction bounds must be non-negative (max_list_items >= 1)")

    def should_compact(
        self,
        *,
        input_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        window_tokens: int,
    ) -> bool:
        """True when true turn context size crosses ``trigger_ratio`` of ``window_tokens``."""
        if window_tokens < 1:
            raise ValueError("window_tokens must be positive")
        total = max(0, input_tokens) + max(0, cache_read_tokens) + max(0, cache_creation_tokens)
        return total >= math.ceil(window_tokens * self.trigger_ratio)


@dataclass(frozen=True)
class CompactionReport:
    """Auditable before/after telemetry for one compaction pass."""

    compacted: Any
    original_chars: int
    compacted_chars: int
    original_tokens: int
    compacted_tokens: int
    reduction_ratio: float
    preserved_ids: tuple[str, ...]
    dropped_records: int
    phase: PhaseBoundary

    def describe(self) -> dict[str, Any]:
        return {
            "original_chars": self.original_chars,
            "compacted_chars": self.compacted_chars,
            "original_tokens": self.original_tokens,
            "compacted_tokens": self.compacted_tokens,
            "reduction_ratio": self.reduction_ratio,
            "preserved_ids": list(self.preserved_ids),
            "dropped_records": self.dropped_records,
            "phase": self.phase,
        }


def _serialize(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _normalize_ids(required_ids: Sequence[str] | None) -> tuple[str, ...]:
    ordered: list[str] = []
    seen: set[str] = set()
    for ident in required_ids or ():
        if not isinstance(ident, str) or not ident.strip():
            raise ValueError("required_ids must contain non-empty strings")
        if ident not in seen:
            seen.add(ident)
            ordered.append(ident)
    return tuple(ordered)


def _contains_any(value: Any, ids: tuple[str, ...]) -> bool:
    if not ids:
        return False
    blob = _serialize(value)
    return any(ident in blob for ident in ids)


def _compact_list(
    items: list[Any], required_ids: tuple[str, ...], policy: CompactionPolicy
) -> tuple[list[Any], int]:
    if len(items) <= policy.max_list_items:
        return list(items), 0

    matched_indices = [idx for idx, item in enumerate(items) if _contains_any(item, required_ids)]
    kept_indices: set[int] = set(matched_indices)

    head_end = min(len(items), policy.keep_head_items)
    for idx in range(head_end):
        if len(kept_indices) >= policy.max_list_items:
            break
        kept_indices.add(idx)

    tail_start = max(0, len(items) - policy.keep_tail_items)
    for idx in range(tail_start, len(items)):
        if len(kept_indices) >= policy.max_list_items:
            break
        kept_indices.add(idx)

    # Always keep every record carrying a required identifier, even above max_list_items.
    kept_indices.update(matched_indices)
    ordered = [items[idx] for idx in sorted(kept_indices)]
    dropped = len(items) - len(ordered)
    if dropped > 0:
        ordered.append({"_compacted": True, "dropped_items": dropped, "total_items": len(items)})
    return ordered, dropped


def _compact_text(text: str, required_ids: tuple[str, ...], policy: CompactionPolicy) -> str:
    if len(text) <= policy.max_chars:
        return text
    lines = text.splitlines()
    if len(lines) > 1:
        kept = [line for line in lines if any(ident in line for ident in required_ids)]
        if kept:
            summary = f"[compacted {len(lines) - len(kept)} lines]"
            candidate = "\n".join([*kept, summary])
            if len(candidate) <= policy.max_chars:
                return candidate
    if required_ids:
        anchor = " | ".join(required_ids)
        head_budget = max(0, policy.max_chars - len(anchor) - 24)
        return f"{text[:head_budget]} ... [ids: {anchor}]"
    return text[: max(0, policy.max_chars - 16)] + " ... [compacted]"


def _compact_value(
    payload: Any, required_ids: tuple[str, ...], policy: CompactionPolicy
) -> tuple[Any, int]:
    if isinstance(payload, list):
        return _compact_list(payload, required_ids, policy)
    if isinstance(payload, Mapping):
        compacted_map: dict[str, Any] = {}
        dropped_total = 0
        for key, value in payload.items():
            sub_val, sub_dropped = _compact_value(value, required_ids, policy)
            compacted_map[str(key)] = sub_val
            dropped_total += sub_dropped
        return compacted_map, dropped_total
    if isinstance(payload, str):
        return _compact_text(payload, required_ids, policy), 0
    return payload, 0


def compact_tool_output(
    payload: Any,
    *,
    required_ids: Sequence[str] | None = None,
    policy: CompactionPolicy | None = None,
    token_counter: TokenCounter = default_token_counter,
    phase: PhaseBoundary = "post_explore",
) -> CompactionReport:
    """Compact an oversized tool output while proving every ``required_id`` survived.

    Raises :class:`CompactionIntegrityError` if any declared identifier is missing
    from the source payload, missing after compaction, or cannot fit inside the
    configured char/token budget.
    """
    cfg = policy or CompactionPolicy()
    ids = _normalize_ids(required_ids)
    original_text = _serialize(payload)
    original_chars = len(original_text)
    original_tokens = token_counter(original_text)

    missing_in_source = [ident for ident in ids if ident not in original_text]
    if missing_in_source:
        raise CompactionIntegrityError(
            f"required_ids not present in source payload: {missing_in_source}"
        )

    if original_chars <= cfg.max_chars and original_tokens <= cfg.max_tokens:
        return CompactionReport(
            compacted=payload,
            original_chars=original_chars,
            compacted_chars=original_chars,
            original_tokens=original_tokens,
            compacted_tokens=original_tokens,
            reduction_ratio=0.0,
            preserved_ids=ids,
            dropped_records=0,
            phase=phase,
        )

    compacted, dropped = _compact_value(payload, ids, cfg)
    compacted_text = _serialize(compacted)
    compacted_chars = len(compacted_text)
    compacted_tokens = token_counter(compacted_text)

    # If still over budget after list/line trimming, fail closed rather than silently dropping IDs.
    if compacted_chars > cfg.max_chars or compacted_tokens > cfg.max_tokens:
        raise CompactionIntegrityError(
            f"compacted payload ({compacted_chars} chars, {compacted_tokens} tokens) "
            f"still exceeds budget ({cfg.max_chars} chars, {cfg.max_tokens} tokens) "
            "while preserving required_ids"
        )

    missing_after = [ident for ident in ids if ident not in compacted_text]
    if missing_after:
        raise CompactionIntegrityError(f"compaction lost required_ids: {missing_after}")

    reduction = round(1.0 - (compacted_chars / max(1, original_chars)), 4)
    return CompactionReport(
        compacted=compacted,
        original_chars=original_chars,
        compacted_chars=compacted_chars,
        original_tokens=original_tokens,
        compacted_tokens=compacted_tokens,
        reduction_ratio=max(0.0, reduction),
        preserved_ids=ids,
        dropped_records=dropped,
        phase=phase,
    )
