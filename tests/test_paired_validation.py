import importlib.util
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from hel.core.adapter import get_adapter
from hel.core.harness import load_harness
from hel.core.util import read_json
from hel.evaluation.datasets import load_dataset

spec = importlib.util.spec_from_file_location(
    "paired_validation", Path(__file__).parents[1] / "scripts/paired_validation.py"
)
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def test_frozen_plan_cost_and_noise(lab, monkeypatch, tmp_path):
    base = lab / "harnesses/search-llm-agent"
    cand = tmp_path / "candidate"
    shutil.copytree(base, cand)
    prompt = cand / "prompts/system.md"
    prompt.write_text(prompt.read_text() + "\nBe concise.\n")
    data = load_dataset("search-v2", "dev")
    monkeypatch.setattr(study, "load_dataset", lambda *_: replace(data, tasks=data.tasks[:2]))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "unused"))
    calls = []

    def fake(req):
        calls.append(req["model"])
        return dict(
            content=[dict(type="tool_use", id="id", name="submit_results", input={"ids": []})],
            stop_reason="tool_use",
            usage=dict(input_tokens=50, output_tokens=50),
        )

    monkeypatch.setattr(get_adapter("search-llm"), "model_fn", fake)
    args = ["--baseline", str(base), "--candidate", str(cand), "--budget-usd", "1"]
    study.main([*args, "--out", str(tmp_path / "plan")])
    plan = read_json(tmp_path / "plan/plan.json")
    assert not calls and plan["plan"]["factor"] == "harness"
    run = [*args, "--approve-plan", plan["sha"], "--out", str(tmp_path / "live")]
    with pytest.raises(SystemExit):
        study.main([*run, "--budget-usd", "2"])
    assert not calls
    study.main(run)
    assert len(calls) == 30
    assert read_json(tmp_path / "live/spend.json")["spent_usd"] > 0
    assert read_json(tmp_path / "live/results.json")["results"]["aa"]["report"]["delta_pp"] == 0
    policy = cand / "policies/model.yaml"
    policy.write_text(policy.read_text().replace("effort: low", "effort: high"))
    with pytest.raises(ValueError, match="one factor"):
        study.factor(load_harness(base), load_harness(cand))
    shutil.copyfile(base / "prompts/system.md", prompt)
    assert study.factor(load_harness(base), load_harness(cand)) == "effort"
