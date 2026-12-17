"""Offline receipt and reservation checks for the future OpenAI transport."""

from __future__ import annotations

import pytest

from hel.control.openai_budget import (
    OpenAIPrice,
    PricedRequest,
    UsageUnavailableError,
    price_request,
    receipt_from_response,
    reserve_openai_request,
)
from hel.control.spend import SpendLimitReached, ledger_scope

PRICE = OpenAIPrice("gpt-6.2-sol", "2026-12-17", 2.0, 10.0, 0.1)
REQUEST = PricedRequest("live.example", "req-001", "gpt-6.2-sol", "2026-12-17", 6000, 1000, 800)


def response(**overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "id": "resp_001",
        "model": REQUEST.model,
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "secret"}]}],
        "usage": {
            "input_tokens": 2400,
            "output_tokens": 180,
            "input_tokens_details": {"cached_tokens": 400},
            "output_tokens_details": {"reasoning_tokens": 90},
        },
    }
    result.update(overrides)
    return result


def test_price_bound_and_response_receipt_exclude_response_content():
    assert price_request(REQUEST, PRICE) == pytest.approx(0.022)
    receipt = receipt_from_response(REQUEST, PRICE, response())
    assert receipt.actual_usd == pytest.approx(0.00584)
    assert receipt.usage.reasoning_tokens == 90
    audit = receipt.audit_data()
    assert audit["response_id"] == "resp_001"
    assert "secret" not in str(audit)
    assert len(audit["response_sha256"]) == 64


@pytest.mark.parametrize(
    "payload",
    [
        {"id": "resp_001"},
        response(usage={}),
        response(model="other"),
        response(id=""),
        response(
            usage={
                "input_tokens": 1,
                "output_tokens": 1,
                "input_tokens_details": {"cached_tokens": 2},
                "output_tokens_details": {"reasoning_tokens": 0},
            }
        ),
        response(
            usage={
                "input_tokens": 1,
                "output_tokens": 1,
                "total_tokens": 3,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            }
        ),
        response(
            usage={
                "input_tokens": 1,
                "output_tokens": 1,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 2},
            }
        ),
    ],
)
def test_receipt_refuses_missing_or_incoherent_usage(payload):
    with pytest.raises(UsageUnavailableError):
        receipt_from_response(REQUEST, PRICE, payload)


def test_reserves_before_dispatch_then_reconciles_usage():
    with ledger_scope(0.03) as ledger:
        with reserve_openai_request(REQUEST, PRICE) as pending:
            assert ledger.reserved_usd == pytest.approx(0.022)
            receipt = pending.reconcile(response())
        assert receipt.actual_usd == pytest.approx(0.00584)
        assert ledger.report()["estimated_usage_usd"] == pytest.approx(0.00584)
        assert ledger.reserved_usd == 0


def test_missing_usage_charges_the_reserved_bound():
    with (
        ledger_scope(0.022) as ledger,
        pytest.raises(UsageUnavailableError),
        reserve_openai_request(REQUEST, PRICE) as pending,
    ):
        pending.reconcile({"id": "resp_001"})
    assert ledger.report()["unknown_bound_usd"] == pytest.approx(0.022)
    with pytest.raises(SpendLimitReached):
        ledger.reserve("follow-up", 0.000001)


def test_cap_refuses_before_dispatch_and_price_card_must_match():
    with (
        ledger_scope(0.01),
        pytest.raises(SpendLimitReached),
        reserve_openai_request(REQUEST, PRICE),
    ):
        pytest.fail("provider must not start")
    other = OpenAIPrice("gpt-6.1-terra", "2026-12-17", 1, 5, 0.05)
    with pytest.raises(ValueError, match="pinned price"):
        price_request(REQUEST, other)
