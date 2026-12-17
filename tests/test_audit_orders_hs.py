import importlib.util
import json
import sqlite3
from pathlib import Path


def _module():
    script = Path(__file__).parents[1] / "scripts/audit_orders_hs.py"
    spec = importlib.util.spec_from_file_location("audit_orders_hs", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _db(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE calls(stage TEXT,model TEXT,bound REAL,cost REAL,input INTEGER,"
            "output INTEGER,request_id TEXT,status TEXT)"
        )
        db.executemany(
            "INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)",
            [
                ("old", "claude-haiku-5-5", 1, 9.3648677, 93648677, 0, "old", "ok"),
                ("oh_h_base", "claude-haiku-5-5", 1, 0.000003, 10, 4, "h1", "ok"),
                ("oh_s_base", "claude-sonnet-5-5", 1, 0.00006, 10, 4, "s1", "ok"),
            ],
        )


def _cassette(path: Path, model: str) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "tool": "model",
                "args": {"model": model, "secret": "do not report"},
                "output": {"output": {"usage": {"input_tokens": 10, "output_tokens": 4}}},
            }
        )
        + "\n"
    )


def test_audit_allows_absent_optional_arms(tmp_path: Path):
    module = _module()
    _db(tmp_path / "account.sqlite")
    _cassette(tmp_path / "oh_h_base/store/runs/r1/cassette.jsonl", "claude-haiku-5-5")
    _cassette(tmp_path / "oh_s_base/store/runs/r1/cassette.jsonl", "claude-sonnet-5-5")
    report = module.audit(tmp_path)
    assert report["comparison_usd"] == 0.000063
    assert not report["anomalies"]
    assert "do not report" not in json.dumps(report)


def test_audit_flags_budget_and_wrong_model(tmp_path: Path):
    module = _module()
    _db(tmp_path / "account.sqlite")
    with sqlite3.connect(tmp_path / "account.sqlite") as db:
        db.execute(
            "UPDATE calls SET model='claude-haiku-5-5', cost=0.7, input=0, output=1400000 "
            "WHERE stage='oh_s_base'"
        )
    report = module.audit(tmp_path)
    assert "orders comparison budget exceeded" in report["anomalies"]
    assert any("wrong model" in item for item in report["anomalies"])
