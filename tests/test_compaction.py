"""Offline tests for token-aware context compaction with required-ID preservation (P46.1)."""

from __future__ import annotations

import pytest

from hel.control.compaction import (
    CompactionIntegrityError,
    CompactionPolicy,
    compact_tool_output,
)


def test_compacts_200_order_records_over_60_percent_while_preserving_required_ids() -> None:
    records = [
        {
            "order_id": f"ORD-{i:04d}",
            "status": "delivered" if i % 2 == 0 else "pending",
            "amount": 1000 + i,
            "notes": f"customer shipment tracking metadata record number {i:04d}",
        }
        for i in range(200)
    ]
    records[137]["idempotency_key"] = "idem_a10_991"
    payload = {"orders": records, "service": "helpdesk"}

    policy = CompactionPolicy(max_chars=4_000, max_tokens=1_200, max_list_items=8)
    report = compact_tool_output(
        payload,
        required_ids=["ORD-0137", "idem_a10_991"],
        policy=policy,
        phase="post_explore",
    )

    assert report.reduction_ratio > 0.60
    assert report.compacted_chars <= policy.max_chars
    assert report.compacted_tokens <= policy.max_tokens
    assert report.preserved_ids == ("ORD-0137", "idem_a10_991")
    assert report.dropped_records > 180

    compacted_orders = report.compacted["orders"]
    assert any(
        isinstance(row, dict)
        and row.get("order_id") == "ORD-0137"
        and row.get("idempotency_key") == "idem_a10_991"
        for row in compacted_orders
    )
    assert compacted_orders[-1]["_compacted"] is True


def test_compaction_fails_closed_when_required_id_cannot_fit_or_is_missing() -> None:
    # 1. Required ID absent in source fails immediately.
    with pytest.raises(CompactionIntegrityError, match="not present in source"):
        compact_tool_output({"orders": [{"order_id": "A10"}]}, required_ids=["MISSING-99"])

    # 2. Required records exceed budget -> fails closed instead of silently dropping IDs.
    large_required = [{"order_id": f"REQ-{i}", "blob": "x" * 100} for i in range(10)]
    tight = CompactionPolicy(max_chars=128, max_tokens=32, max_list_items=2)
    with pytest.raises(CompactionIntegrityError, match="still exceeds budget"):
        compact_tool_output(
            {"orders": large_required},
            required_ids=[f"REQ-{i}" for i in range(10)],
            policy=tight,
        )


def test_phase_trigger_uses_true_turn_tokens_including_cache_tokens() -> None:
    policy = CompactionPolicy(trigger_ratio=0.8)
    # 90k input + 75k cache_read = 165k >= 80% of 200k window -> trigger!
    assert policy.should_compact(
        input_tokens=90_000,
        cache_read_tokens=75_000,
        cache_creation_tokens=0,
        window_tokens=200_000,
    )
    # 90k input + 10k cache = 100k < 160k -> do not compact yet.
    assert not policy.should_compact(
        input_tokens=90_000,
        cache_read_tokens=10_000,
        window_tokens=200_000,
    )
