"""The Claude orders pilot is offline-testable and owns no spend ledger."""

from __future__ import annotations

import json
import re

import pytest

from hel.control.spend import ledger_scope
from hel.core.adapter import get_adapter
from hel.core.util import read_json, read_jsonl
from scripts.claude_orders_pilot import run


def _call(name: str, payload: dict[str, str], number: int) -> dict[str, object]:
    return {"type": "tool_use", "id": f"tool_{number}_{name}", "name": name, "input": payload}


def fake_model(request):
    """A deterministic tool-loop model for public v3 DEV and SELECTION tasks."""
    query = str(request["messages"][0]["content"]).lower()
    order_id = re.search(r"\b\d{4,6}\b", query).group(0)
    stage = sum(message["role"] == "assistant" for message in request["messages"])
    usage = {"input_tokens": 30, "output_tokens": 10}
    if stage == 0:
        blocks = [_call("get_order", {"order_id": order_id}, 1)]
    elif "status" in query:
        raw = request["messages"][-1]["content"][0]["content"]
        state = json.loads(raw)
        blocks = [_call("finish", {"intent": "status", "reply": str(state["status"])}, 2)]
    elif stage == 1 and "cancel" in query:
        blocks = [_call("cancel_order", {"order_id": order_id}, 2)]
    elif (stage == 1 and "cancel" not in query) or (stage == 2 and "cancel" in query):
        blocks = [_call("list_payments", {"order_id": order_id}, stage + 1)]
    else:
        payload = json.loads(request["messages"][-1]["content"][0]["content"])
        payments = payload["payments"]
        refund = [
            _call("refund_payment", {"payment_id": str(item["id"])}, index + 10)
            for index, item in enumerate(payments)
            if item.get("status") == "captured"
        ]
        intent = (
            "cancel"
            if "cancel" in query
            else "duplicate_charge"
            if "duplicate" in query
            else "refund"
        )
        blocks = [*refund, _call("finish", {"intent": intent, "reply": "done"}, 99)]
    return {"content": blocks, "stop_reason": "tool_use", "usage": usage}


def test_pilot_requires_a_caller_owned_ledger(monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    with pytest.raises(RuntimeError, match="caller-owned"):
        run(tmp_path / "out")


def test_pilot_records_three_repeat_quality_safety_and_costs(monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    adapter = get_adapter("orders-llm")
    previous, adapter.model_fn = adapter.model_fn, fake_model
    try:
        with ledger_scope(5.0):
            report = run(tmp_path / "out")
    finally:
        adapter.model_fn = previous
    saved = read_json(tmp_path / "out" / "pilot.json")
    rows = read_jsonl(tmp_path / "out" / "per_task.jsonl")
    assert report == saved and saved["status"] == "completed"
    assert set(saved["splits"]) == {"dev", "selection"}
    assert all(saved["splits"][split]["repeats"] == 3 for split in saved["splits"])
    assert len(rows) == 3 * (24 + 24)
    assert saved["splits"]["dev"]["costs"]["total_usd"] > 0
    assert saved["ledger"]["spent_usd"] > 0
    assert all("unsafe_signals" in row and "failed_checks" in row for row in rows)
