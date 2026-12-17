"""Public CLI regression test. A recipe must never get around pre-call admission."""

import pytest

from hel.cli import main
from hel.core.adapter import get_adapter
from hel.core.util import read_json
from hel.evolution.llm_proposer import LLMProposer


def test_opro_first_call_is_refused_when_the_budget_is_insufficient(lab, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No paid call is allowed when even the first reservation is too large")

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    monkeypatch.setattr(get_adapter("search-llm"), "model_fn", forbidden)
    monkeypatch.setattr(LLMProposer, "_get_client", forbidden)
    args = [
        "evolve",
        "--harness",
        str(lab / "harnesses/search-llm-agent"),
        "--dataset",
        "search-v2",
        "--recipe",
        "opro-v1",
    ]
    with pytest.raises(SystemExit, match="budget"):
        main(args)
    assert not list(tmp_path.iterdir())
    assert main([*args, "--budget-usd", "0.0000001"]) == 2
    (summary_path,) = tmp_path.glob("evolution/*/summary.json")
    summary = read_json(summary_path)
    assert summary["stop_reason"] == "budget_incomplete"
    assert summary["settings"]["recipe"]["id"] == "opro-v1"
    assert summary["rounds"] == []
    assert summary["final_sha"] == summary["start_sha"]
    ledger = read_json(summary_path.parent / "spend.json")
    assert ledger["spent_usd"] == 0 and ledger["reserved_usd"] == 0
    assert not list(tmp_path.glob("rounds/*/decision.json"))
