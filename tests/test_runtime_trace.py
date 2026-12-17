"""Offline trace invariants and fixture-independent inspection."""

import json
from pathlib import Path

import pytest

from hel.cli import main
from hel.core.types import Task
from hel.runtime import orders
from hel.runtime.trace import dev_input, digest, inspect_trace, save_trace


@pytest.mark.parametrize("scenario", [{}, {"faulty": True}, {"status": "paid"}, {"max_chars": 10}])
def test_replay_never_constructs_live_tools(tmp_path, monkeypatch, scenario):
    path = tmp_path / "trace.json"
    original = orders.record(**scenario)
    save_trace(path, original)
    monkeypatch.setattr(orders, "make_tools", lambda *_: pytest.fail("live tool constructed"))
    assert orders.replay(path).model_dump(mode="json") == original.model_dump(mode="json")
    with pytest.raises(FileExistsError):
        save_trace(path, original)


@pytest.mark.parametrize("field", ["runtime", "fixture", "tools", "inputs"])
def test_changed_contract_even_with_valid_file_checksum(tmp_path, field):
    path = tmp_path / "trace.json"
    original = orders.record()
    changed = original.compatibility.model_copy(update={field: "changed"})
    save_trace(path, original.model_copy(update={"compatibility": changed}))
    with pytest.raises(ValueError, match="incompatible"):
        orders.replay(path)


def test_manifest_tamper_even_with_recomputed_hashes(tmp_path):
    path = tmp_path / "trace.json"
    save_trace(path, orders.record())
    raw = json.loads(path.read_text())
    payload = raw["payload"]
    w = payload["windows"][0]
    w["manifest"]["included"][0]["content_sha256"] = "altered"
    w["sha256"] = digest(w["manifest"])
    payload["context_digest"] = digest([x["sha256"] for x in payload["windows"]])
    raw["sha256"] = digest(payload)
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="diverged"):
        orders.replay(path)


def test_legacy_empty_and_tampered_record(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text("[]")
    assert inspect_trace(path) == {"status": "empty", "inspection_only": True}
    with pytest.raises(ValueError):
        orders.replay(path)
    path.write_text('{"payload":{},"sha256":"wrong"}')
    with pytest.raises(ValueError, match="checksum"):
        inspect_trace(path)


def test_source_retention_denied(tmp_path):
    path = tmp_path / "trace.json"
    save_trace(path, orders.record())
    with pytest.raises(ValueError, match="retention"):
        orders.replay(path, allowed_sources=frozenset({"orders-policy", "request"}))


def test_configured_secrets_are_redacted_before_persistence(tmp_path):
    path = tmp_path / "trace.json"
    trace = orders.record()
    trace.result["private"] = {"customer": "personal-data", "Password": "private-value"}
    save_trace(path, trace, sensitive=["customer"])
    assert "personal-data" not in path.read_text()
    assert "private-value" not in path.read_text()
    assert inspect_trace(path)["inspection_only"]
    with pytest.raises(ValueError, match="inspection only"):
        orders.replay(path)


def test_only_dev_query_reaches_planner():
    task = Task(
        id="x",
        family_id="f",
        category="orders",
        query="public",
        split="dev",
        dataset_version="v1",
        forbidden=["gold-marker"],
    )
    assert dev_input(task).model_dump() == {"task_id": "x", "query": "public"}
    for split in ("sealed", "selection"):
        with pytest.raises(ValueError, match="DEV"):
            dev_input(task.model_copy(update={"split": split, "query": "sealed-query"}))


def test_cli_trace_report(tmp_path: Path, capsys):
    path = str(tmp_path / "run.json")
    assert main(["runtime", "record", path, "--faulty"]) == 0
    before = json.loads(capsys.readouterr().out)
    assert before.pop("sha256")
    assert main(["runtime", "inspect", path]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["result"]["status"].upper() == "REJECTED"
    assert [r["seq"] for r in report["cassette"]] == [1, 2]
    first = report["windows"][0]
    assert first["trust_counts"] == {"trusted": 2, "untrusted": 1}
    assert first["manifest"]["omitted"][0]["item_id"] == "history"
    assert main(["runtime", "replay", path]) == 0
    assert json.loads(capsys.readouterr().out) == before


def test_order_evidence_binds_plan_receipts_and_tool_registry():
    trace = orders.record()
    assert trace.result["plan"]["claimed_outcome"] == orders.GOAL
    assert trace.result["plan"]["verification_requirements"]
    assert trace.result["limits"]["max_actions"] == 2
    assert [v["terminal"] for v in trace.result["findings"]] == [False, True]
    assert trace.result["observations"][1]["receipt"]["idempotency_key"]
    for window in trace.windows:
        refs = {item["source"] for item in window.manifest["included"]}
        assert "registry:" + trace.result["tool_registry"]["sha256"] in refs


def test_replay_checks_independent_state_even_with_valid_file_checksum(tmp_path):
    path = tmp_path / "forged.json"
    trace = orders.record()
    trace.checkpoints[1] = trace.checkpoints[0]
    save_trace(path, trace)
    with pytest.raises(ValueError, match="diverged"):
        orders.replay(path)


def test_cli_refuses_overwrite_and_invalid_trace(tmp_path, capsys):
    path = tmp_path / "trace.json"
    path.write_text("arbitrary sensitive text")
    for action in ("record", "inspect", "replay"):
        assert main(["runtime", action, str(path)]) == 2
        assert "sensitive" not in capsys.readouterr().err
        assert path.read_text() == "arbitrary sensitive text"
