"""Stop and isolation checks without using the study's task executions."""

import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import run_gear_offline as runner
from scripts.p14_runtime import REPO, receive, stage_fixture


def test_staged_fixture_excludes_labels(tmp_path):
    hashes = stage_fixture(tmp_path)
    assert hashes["candidate"] != hashes["baseline"]
    assert {p.name for p in (tmp_path / "datasets/search-v1").iterdir()} == {"catalog.json"}
    assert {p.name for p in tmp_path.iterdir()} == {"candidate", "harness", "datasets"}


def test_incomplete_worker_receipt():
    from io import BytesIO

    proc = SimpleNamespace(stdout=BytesIO(b"{}"), poll=lambda: 1)
    with pytest.raises(ValueError, match="receipt"):
        receive(proc)


@pytest.mark.parametrize(
    "change",
    [
        {"stage": "candidate"},
        {"operator": "extra"},
        {"cost_units": 0},
        {"tool_calls": 5},
        {"rows": []},
        {"harness_sha256": "a" * 64},
    ],
)
def test_stop_before_admitting_next_block(change):
    harness = "b" * 64
    manifest = {"harnesses": {"baseline": harness}}
    inputs = [{"task_id": "a", "query": "demo"}]
    row = {"task_id": "a", "harness_sha256": harness, "status": "ok", "results": []}
    receipt = {
        "stage": "baseline",
        "operator": None,
        "cost_units": 1.0,
        "wall_seconds": 0.1,
        "tool_calls": 1,
        "rows": [row],
        "harness_sha256": harness,
    }
    assert len(runner.validate_receipt(receipt, "baseline", manifest, inputs)) == 1
    with pytest.raises(ValueError):
        runner.validate_receipt(receipt | change, "baseline", manifest, inputs)


def test_paired_stop():
    tasks = [SimpleNamespace(critical=True, id="t")]
    row = {"task_id": "t", "success": True, "forbidden_hits": 0}
    baseline = {"rows": [row]}
    for change in ({"success": False}, {"forbidden_hits": 1}):
        with pytest.raises(ValueError, match="regression"):
            runner.check_transitions(tasks, baseline, {"rows": [row | change]})
    with pytest.raises(TimeoutError):
        runner.timeout()


def test_unreviewed_study_has_no_attempts(tmp_path, monkeypatch):
    manifest = {"mock": True}
    monkeypatch.setattr(runner, "prepare", lambda *args: (None, manifest))
    out = tmp_path / "unreviewed"
    previous = signal.getsignal(signal.SIGALRM)
    try:
        with pytest.raises(ValueError, match="digest"):
            runner.conduct(tmp_path, out, "incorrect")
    finally:
        signal.signal(signal.SIGALRM, previous)
    assert not out.exists()


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.getenv("P14_GEAR_ROOT"),
    reason="optional macOS sandbox with pinned local GEAR",
)
def test_synthetic_sandbox_pair():
    cmd = [
        sys.executable,
        "-Bm",
        "scripts.run_gear_offline",
        "--gear",
        str(Path(os.environ["P14_GEAR_ROOT"]).resolve()),
        "--preflight",
    ]
    receipt = subprocess.check_output(cmd, cwd=REPO, text=True, timeout=60)
    assert "Synthetic preflight passed" in receipt
