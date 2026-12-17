import json

from hel.studies.pilot_summary import summarize


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n")


def test_summary_uses_recorded_cassette_usage_and_keeps_raw_content_out(tmp_path):
    datasets = tmp_path / "datasets"
    write(datasets / "demo" / "MANIFEST.json", {"id": "demo"})
    write(datasets / "demo" / "dev.jsonl", {"id": "task-1", "query": "private query"})
    store = tmp_path / "store"
    run = {
        "run_id": "run-1",
        "harness_sha": "h" * 64,
        "fixture_sha": "f" * 64,
        "task_id": "task-1",
        "status": "ok",
        "cost_units": 0.003,
        "secret": "omit",
    }
    write(store / "runs" / "run-1" / "run.json", run)
    cassette = {
        "tool": "model",
        "cost_units": 0.003,
        "output": {"output": {"usage": {"input_tokens": 12, "output_tokens": 7}}},
        "args": {"prompt": "do not report"},
    }
    write(store / "runs" / "run-1" / "cassette.jsonl", cassette)
    failed = {**run, "run_id": "run-2", "status": "error", "cost_units": 0.0}
    write(store / "runs" / "run-2" / "run.json", failed)
    report = summarize(store, datasets)
    row = report["run_groups"][0]
    assert row["dataset"] == "demo" and row["runs"] == 2 and row["failed_runs"] == 1
    assert row["model_calls"] == 1 and row["input_tokens"] == 12 and row["output_tokens"] == 7
    assert row["missing_cassettes"] == 1 and row["cost_mismatch_runs"] == 0
    assert "private query" not in json.dumps(report) and "do not report" not in json.dumps(report)


def test_fixture_signature_disambiguates_shared_task_ids(tmp_path):
    datasets = tmp_path / "datasets"
    for dataset, catalog in (("one", "a" * 64), ("two", "b" * 64)):
        write(
            datasets / dataset / "MANIFEST.json",
            {"id": dataset, "checksums": {"catalog.json": catalog}},
        )
        write(datasets / dataset / "dev.jsonl", {"id": "shared"})
    store = tmp_path / "store"
    write(
        store / "runs" / "x" / "run.json",
        {"harness_sha": "h", "fixture_sha": "b" * 64, "task_id": "shared", "status": "ok"},
    )
    report = summarize(store, datasets)
    assert report["run_groups"][0]["dataset"] == "two"


def test_summary_does_not_read_sealed_name_and_compares_runner_precision(tmp_path):
    datasets = tmp_path / "datasets"
    write(datasets / "demo" / "MANIFEST.json", {"id": "demo"})
    write(datasets / "demo" / "sealed.jsonl", {"id": "sealed-task"})
    store = tmp_path / "store"
    write(
        store / "runs" / "run" / "run.json",
        {
            "harness_sha": "h",
            "fixture_sha": "f",
            "task_id": "sealed-task",
            "status": "ok",
            "cost_units": 0.0,
        },
    )
    write(
        store / "runs" / "run" / "cassette.jsonl",
        {"tool": "catalog", "cost_units": 0.0000004},
    )
    report = summarize(store, datasets)
    row = report["run_groups"][0]
    assert row["dataset"] == "unknown"
    assert row["cost_mismatch_runs"] == 0
    assert row["cassette_cost_units"] == 0.0000004
