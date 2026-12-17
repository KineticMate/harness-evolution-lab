from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from scripts.p14_executor import execute, materialize
from scripts.p14_hel import run

REPO = Path(__file__).resolve().parents[1]


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    shutil.copytree(REPO / "tests/fixtures/search-agent-v0.1.0", root / "harness")
    shutil.copytree(REPO / "tests/fixtures/search-agent-v0.1.0", root / "candidate")
    (root / "datasets/search-v1").mkdir(parents=True)
    shutil.copy2(REPO / "datasets/search-v1/catalog.json", root / "datasets/search-v1/catalog.json")
    config = root / "candidate/policies/constraints.yaml"
    payload = yaml.safe_load(config.read_text())
    payload["negation_handling"] = "filter"
    config.write_text(yaml.safe_dump(payload, sort_keys=False))
    return root


def test_executor_runs_real_search_on_redacted_inputs(tmp_path: Path):
    root = _workspace(tmp_path)
    inputs = [{"task_id": "one", "query": "cardboard box"}]
    baseline = execute("baseline", inputs, root)
    candidate = execute("candidate", inputs, root)
    assert baseline["rows"][0]["status"] == "ok"
    assert baseline["rows"][0]["results"]
    assert baseline["harness_sha256"] != candidate["harness_sha256"]
    assert baseline["tool_calls"] == candidate["tool_calls"] == 1
    assert materialize("candidate", root).name == "candidate"


def test_executor_and_adapter_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _workspace(tmp_path)
    with pytest.raises(ValueError, match="redacted"):
        execute("baseline", [{"task_id": "one", "query": "box", "gold": "p1"}], root)
    with pytest.raises(ValueError, match="unapproved"):
        (root / "candidate/policies/retrieval.yaml").write_text("bad: true")
        materialize("candidate", root)
    shutil.copy2(
        root / "harness/policies/retrieval.yaml",
        root / "candidate/policies/retrieval.yaml",
    )
    calls: list[str] = []
    monkeypatch.chdir(root)
    result = run(
        11,
        ["one", "two"],
        lambda stage: calls.append(stage) or {"one": True, "two": False},
    )
    assert calls == ["baseline", "candidate"]
    assert result["receipt_counts"] == {"baseline": 1, "candidate": 1}
    assert result["controller"]["ranked_candidates"] == 1
    with pytest.raises(ValueError, match="unmatched"):
        run(11, ["one"], lambda _: {})
