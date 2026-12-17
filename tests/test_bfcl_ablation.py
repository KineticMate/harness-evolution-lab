import pytest

from scripts.bfcl_ablation import api, full, prompts
from scripts.bfcl_ablation_cases import WHEEL, audit
from scripts.bfcl_ablation_report import holm


def test_prompt_component_boundaries():
    task = {
        "text": "Find Alice and Bob",
        "function": [{"name": "find", "parameters": {"properties": {"name": {"type": "string"}}}}],
    }
    p = prompts(task, "winner")
    assert p["B"] == api.BASE and p["P"] == "winner"
    assert p["PSR"] == "winner\n" + full.instruction(task, 2)
    assert p["PSR"] == p["PS"] + " " + p["R"].split("\n", 1)[1]
    assert p["SR"] == p["S"] + " " + p["PR"].split("\n", 1)[1]
    assert p["P"] not in p["M"]


def test_holm_monotone():
    assert holm({"x": 0.04, "y": 0.05, "z": 0.9}) == {"x": 0.12, "y": 0.12, "z": 0.9}


@pytest.mark.skipif(not WHEEL.exists(), reason="requires pinned BFCL data")
def test_ablation_holdout():
    assert audit()["tools_reused_from_prior"] == 0
