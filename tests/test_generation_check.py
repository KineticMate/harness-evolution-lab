import json
import sqlite3

from hel.studies.generation_check import check


def receipt_db(path):
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE calls(stage TEXT,model TEXT,bound REAL,cost REAL,input INTEGER,"
            "output INTEGER,request_id TEXT,status TEXT)"
        )
        connection.executemany(
            "INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)",
            [
                ("gen1", "claude-haiku-5-5", 1, 0.002, 10, 4, "h1", "ok"),
                ("gen1", "claude-opus-5-5", 1, 0.03, 20, 2, "o1", "ok"),
                ("outside", "claude-haiku-5-5", 1, 0.01, 1, 1, "x", "ok"),
            ],
        )


def cassette(path, model="claude-haiku-5-5", input_tokens=10, output_tokens=4, cost=0.002):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "tool": "model",
                "args": {"model": model, "secret": "never report"},
                "output": {
                    "output": {
                        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens}
                    }
                },
                "cost_units": cost,
            }
        )
        + "\n"
    )


def test_generation_check_reconciles_and_reports_anomalies(tmp_path):
    receipt_db(tmp_path / "account.sqlite")
    cassette(tmp_path / "gen1/store/runs/r1/cassette.jsonl")
    report = check(tmp_path)
    gen1 = report["generations"][0]
    assert gen1["haiku_difference"] == {
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost": 0.0,
    }
    assert gen1["opus_receipts"]["calls"] == 1
    assert any("unexpected receipt stages" in item for item in report["anomalies"])
    assert any("gen2: missing store/runs" in item for item in report["anomalies"])
    assert "never report" not in json.dumps(report)


def test_unresolved_and_duplicate_calls_are_visible(tmp_path):
    receipt_db(tmp_path / "account.sqlite")
    with sqlite3.connect(tmp_path / "account.sqlite") as db:
        db.execute("INSERT INTO calls SELECT * FROM calls WHERE request_id='h1'")
        db.execute("INSERT INTO calls(stage,status) VALUES('gen2','reserved')")
    report = check(tmp_path)
    assert "missing or duplicate request ID" in report["anomalies"]
    assert "gen2: incomplete receipt" in report["anomalies"]
    assert report["incremental_usd"] == 0.044
