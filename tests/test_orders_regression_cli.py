"""The review generator must verify source evidence before writing anything."""

import subprocess
import sys
from pathlib import Path

from hel.core.harness import load_harness
from hel.core.util import read_json, write_json
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import evaluate, run_dir


def test_generator_checks_source_and_preserves_review(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    data = load_dataset("orders-v3", "dev")
    harness = load_harness(lab / "harnesses/orders-agent")
    sample = evaluate(harness, data, [data.tasks[0]])[0]
    assert not sample.score.success
    script = Path(__file__).parents[1] / "scripts/generate_orders_regressions.py"

    def generate(out):
        return subprocess.run(
            [sys.executable, str(script), "--run", sample.run.run_id, "--out", str(out)],
            capture_output=True,
            text=True,
        )

    out = tmp_path / "review"
    result = generate(out)
    assert result.returncode == 0, result.stderr
    assert len(read_json(out / "candidates.json")["candidates"]) == 4
    assert generate(out).returncode != 0
    assert generate(lab / "datasets/orders-v3/review").returncode != 0
    path = run_dir(sample.run.run_id) / "world.json"
    world = read_json(path)
    world["checkpoints"].pop()
    write_json(path, world)
    rejected = generate(tmp_path / "blocked")
    assert rejected.returncode != 0 and "incomplete or inconsistent" in rejected.stderr
    assert not (tmp_path / "blocked").exists()
