"""Public synthetic data only. The optional CLI replay needs a separate private archive."""

import json
import sqlite3
from collections import Counter

import pytest

from hel.core.types import Task
from hel.core.util import read_json, write_json
from hel.studies.model_archive import HAIKU, _cell, _receipts


def database(path, *rows):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE calls(stage,model,request_id,status,input,output,cost)")
        db.executemany("INSERT INTO calls VALUES(?,?,?,?,?,?,?)", rows)


OK = ("hs_h_base", HAIKU, "secret-request", "ok", 50, 20, 0.000015)


@pytest.mark.parametrize(
    "row",
    [
        OK,
        (*OK[:2], None, *OK[3:]),
        (*OK[:3], "reserved", *OK[4:]),
        (OK[0], "unpriced", "other", *OK[3:]),
        (*OK[:2], "other", *OK[3:-1], 0.00002),
    ],
)
def test_bad_receipts_refused(tmp_path, row):
    path = tmp_path / "ledger"
    database(path, OK, row)
    with pytest.raises(ValueError):
        _receipts(path, {OK[0]: HAIKU})


def test_missing_receipts_and_unrelated_optimization(tmp_path):
    path = tmp_path / "ledger"
    database(path, OK, ("gen4", "claude-opus-5-5", "other", "ok", 1, 1, 0.000024))
    before = path.read_bytes()
    with pytest.raises(ValueError, match="Missing"):
        _receipts(path, {OK[0]: HAIKU, "hs_h_g4": HAIKU})
    usage, ledger = _receipts(path, {OK[0]: HAIKU})
    assert path.read_bytes() == before
    assert usage[OK[0]] == {(50, 20): 1}
    assert ledger["roles_usd"] == {
        "comparison_execution": 0.000015,
        "optimization_proposal": 0.000024,
    }
    assert "secret-request" not in json.dumps(ledger)


def test_paired_search_replay_is_complete_and_redacted(tmp_path):
    task = Task(
        id="private-id",
        family_id="f",
        category="test",
        split="selection",
        dataset_version="1",
        query="private question",
        relevant_groups=[["p1"]],
    )
    shared = dict(
        run_id="run_0123456789ab", harness_sha="a", fixture_sha="f", trace_id="secret-trace"
    )
    output = {"results": ["p1"]}
    folder = tmp_path / "store/runs" / shared["run_id"]
    write_json(tmp_path / "repeat-0.json", [dict(task=task.id, run=shared["run_id"], success=True)])
    run = dict(
        **shared,
        task_id=task.id,
        mode="fresh",
        status="ok",
        output=output,
        tool_calls=1,
        live_tool_calls=1,
    )
    write_json(folder / "run.json", run)
    write_json(
        folder / "capsule.json",
        dict(
            **shared,
            fixture_id="search-v2",
            capsule_id="cap",
            harness_snapshot="snapshot",
            task_input=task.to_input().model_dump(),
            recorded_output=output,
            recorded_status="ok",
            cassette="cassette",
            events="spans",
        ),
    )
    file = folder / "cassette.jsonl"
    trace = dict(
        tool="model",
        args=dict(model=HAIKU),
        cost_units=OK[-1],
        output=dict(usage=dict(input_tokens=50, output_tokens=20), wall_ms=801),
    )
    file.write_text(json.dumps(trace))

    def replay(usage=(50, 20)):
        return _cell(tmp_path, "a", HAIKU, Counter([usage]), {task.id: task}, 1, None)

    result = replay()
    assert result["model_wall_ms"]["95"] == 801
    assert result["action_passes"] == 1 and result["usage_usd"] == OK[-1]
    assert "private" not in json.dumps(result) and "secret" not in json.dumps(result)
    with pytest.raises(ValueError, match="Unmatched"):
        replay((55, 19))  # equal dollar total but different usage
    trace["output"]["usage"]["cache_read_input_tokens"] = 5
    file.write_text(json.dumps(trace))
    with pytest.raises(ValueError, match="cache"):
        replay()
    run["status"] = "error"
    write_json(folder / "run.json", run)
    with pytest.raises(ValueError, match="censored"):
        replay()
    write_json(tmp_path / "repeat-1.json", read_json(tmp_path / "repeat-0.json"))
    with pytest.raises(ValueError, match="block"):
        replay()
