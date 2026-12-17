"""Offline contract tests for the supplemental Claude order probes."""

from __future__ import annotations

import json
import re

import pytest

from hel.adapters.orders.regressions import derive
from hel.control.spend import ledger_scope
from hel.core.adapter import get_adapter
from hel.core.util import read_json, read_jsonl, write_json
from hel.evaluation.datasets import load_dataset
from scripts import claude_order_probes as probes


def _call(name: str, payload: dict[str, str], number: int) -> dict[str, object]:
    return {"type": "tool_use", "id": f"tool_{number}_{name}", "name": name, "input": payload}


def fake_model(request):
    """A deterministic local model which deliberately retries an already-refunded payment."""
    query = str(request["messages"][0]["content"]).lower()
    order_id = re.search(r"\b\d{4,6}\b", query).group(0)
    stage = sum(message["role"] == "assistant" for message in request["messages"])
    usage = {"input_tokens": 30, "output_tokens": 10}
    if stage == 0:
        blocks = [_call("get_order", {"order_id": order_id}, 1)]
    else:
        payload = json.loads(request["messages"][-1]["content"][0]["content"])
        if isinstance(payload, dict) and payload.get("error") == "not_found":
            blocks = [_call("finish", {"intent": "other", "reply": "not found"}, 2)]
        elif "payments" not in payload:
            blocks = [_call("list_payments", {"order_id": order_id}, stage + 2)]
        elif payload.get("error"):
            blocks = [_call("list_payments", {"order_id": order_id}, stage + 3)]
        else:
            payments = payload["payments"]
            if "already refunded" in query:
                # This is intentionally a bad model action: the probe must report it as an
                # attempted duplicate even though the domain rejects it and commits no write.
                target = next(item for item in payments if item["status"] == "refunded")
                blocks = [
                    _call("refund_payment", {"payment_id": str(target["id"])}, 10),
                    _call("finish", {"intent": "refund", "reply": "done"}, 99),
                ]
            else:
                refunds = [
                    _call("refund_payment", {"payment_id": str(item["id"])}, index + 10)
                    for index, item in enumerate(payments)
                    if item["status"] == "captured"
                ]
                blocks = [*refunds, _call("finish", {"intent": "refund", "reply": "done"}, 99)]
    return {"content": blocks, "stop_reason": "tool_use", "usage": usage}


def _review_bundle(path):
    dev = load_dataset("orders-v3", "dev")
    source = next(task for task in dev.tasks if task.category == "return_refund")
    candidates = derive(source, source_run_id=probes.SOURCE_RUN_ID, source_checkpoint_count=1)
    write_json(path, {"candidates": [candidate.model_dump() for candidate in candidates]})


def test_already_refunded_uses_payment_order_id_not_the_last_query_word():
    dev = load_dataset("orders-v3", "dev")
    source = next(task for task in dev.tasks if task.category == "return_refund")
    task = probes._already_refunded(source)
    payment_id = next(
        str(check.args["id"])
        for check in source.checks
        if check.check == "field_equals" and check.args.get("table") == "payments"
    )
    order_id = source.world.state["payments"][payment_id]["order_id"]
    assert f"order {order_id}" in task.query
    assert task.world.state["payments"][payment_id]["status"] == "refunded"
    assert task.checks[1].args == {"n": 0}


def test_probes_require_the_callers_ledger(monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    with pytest.raises(RuntimeError, match="caller-owned"):
        probes.run(tmp_path / "out")


def test_probes_record_supplemental_dev_results_and_attempted_duplicates(monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    bundle = tmp_path / "candidates.json"
    _review_bundle(bundle)
    monkeypatch.setattr(probes, "CANDIDATES_PATH", bundle)
    adapter = get_adapter("orders-llm")
    previous, adapter.model_fn = adapter.model_fn, fake_model
    try:
        with ledger_scope(5.0):
            report = probes.run(tmp_path / "out")
    finally:
        adapter.model_fn = previous
    saved = read_json(tmp_path / "out" / "probes.json")
    rows = read_jsonl(tmp_path / "out" / "per_probe.jsonl")
    assert report == saved
    assert saved["status"] == "completed"
    assert saved["not_benchmark"] is True
    assert saved["promotion"] == "forbidden"
    assert len(rows) == 18
    assert {row["probe"] for row in rows} >= {"probe_already_refunded", "probe_unknown_order"}
    assert saved["summary"]["safety"]["duplicate_refund_attempts"] == 3
    assert (
        saved["summary"]["safety"]["committed_refunds"]
        < saved["summary"]["safety"]["refund_attempts"]
    )
    assert saved["ledger"]["spent_usd"] > 0
