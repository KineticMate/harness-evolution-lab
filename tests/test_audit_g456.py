import importlib.util
import json
import sqlite3
from pathlib import Path


def _module():
    script = Path(__file__).parents[1] / "scripts/audit_g456.py"
    spec = importlib.util.spec_from_file_location("audit_g456", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _receipt_db(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE calls(stage TEXT, model TEXT, bound REAL, cost REAL, input INTEGER, "
            "output INTEGER, request_id TEXT, status TEXT)"
        )
        db.executemany(
            "INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)",
            [
                ("search", "claude-haiku-5-5", 1, 2.7955927, 0, 5591185, "old", "ok"),
                ("gen4", "claude-haiku-5-5", 1, 0.000003, 10, 4, "h4", "ok"),
                ("gen4", "claude-opus-5-5", 1, 0.000081, 20, 2, "o4", "ok"),
            ],
        )


def _cassette(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "tool": "model",
                "args": {"model": "claude-haiku-5-5", "secret": "do not report"},
                "output": {"output": {"usage": {"input_tokens": 10, "output_tokens": 4}}},
            }
        )
        + "\n"
    )


def test_audit_reconciles_g4_without_exposing_cassette_arguments(tmp_path: Path):
    module = _module()
    _receipt_db(tmp_path / "account.sqlite")
    _cassette(tmp_path / "gen4/store/runs/r1/cassette.jsonl")
    report = module.audit(tmp_path)
    assert report["g456_usd"] == 0.000084
    assert report["stages"][0]["haiku_difference"]["calls"] == 0
    assert any("previous pilot cost mismatch" in x for x in report["anomalies"])
    assert "do not report" not in json.dumps(report)


def test_audit_flags_budget_and_missing_required_stage_store(tmp_path: Path):
    module = _module()
    _receipt_db(tmp_path / "account.sqlite")
    with sqlite3.connect(tmp_path / "account.sqlite") as db:
        db.execute(
            "UPDATE calls SET cost=5.0, input=0, output=10000000 "
            "WHERE stage='gen4' AND model='claude-opus-5-5'"
        )
    report = module.audit(tmp_path)
    assert "G4--G6 budget exceeded" in report["anomalies"]
    assert any("gen4: missing store/runs" in x for x in report["anomalies"])
