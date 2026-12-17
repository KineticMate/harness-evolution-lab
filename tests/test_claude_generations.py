"""Offline checks for incremental Claude spend and feedback filtering."""

import importlib.util
from pathlib import Path

import pytest

from hel.control.spend import SpendLimitReached
from hel.core.util import write_json


@pytest.fixture
def pilot(monkeypatch):
    scripts = Path(__file__).parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "claude_generations", scripts / "claude_generations.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_generation_restarts_share_old_and_new_spend(pilot, tmp_path):
    db = tmp_path / "test.sqlite"
    req = {"model": "claude-haiku-5-5", "max_tokens": 2000}
    g1 = pilot.Generations(db, "gen1")
    with pytest.raises(SpendLimitReached):
        g1.reserve(req)
    with g1.db:
        g1.db.execute("insert into calls(stage,cost) values('search',?)", (pilot.PRIOR,))
        g1.db.execute("insert into calls(stage,cost) values('gen1',2.30)")
    with pytest.raises(SpendLimitReached):
        g1.reserve(req)
    g2 = pilot.Generations(db, "gen2")
    _, bound = g2.reserve(req)
    with g2.db:
        g2.db.execute(
            "insert into calls(stage,cost) values('gen2',?)",
            (pilot.CEILINGS[-1] - 2.30 - 1.5 * bound,),
        )
    g3 = pilot.Generations(db, "gen3")
    with pytest.raises(SpendLimitReached):
        g3.reserve(req)
    assert pilot.CEILINGS[-1] <= pilot.BUDGET
    assert pilot.BUDGET + pilot.PRIOR <= 10


def test_generation_feedback_refuses_selection_results(pilot, tmp_path):
    path = tmp_path / "attempts.json"
    attempt = dict(
        proposal_id="p",
        base_harness_sha="a" * 64,
        mechanism="m",
        hypothesis="h",
        diff="diff",
        predicted_delta_pp=2.1,
        outcome="rejected at selection: leak",
    )
    write_json(path, [attempt])
    with pytest.raises(ValueError, match="feedback"):
        pilot.history_for([path])
    attempt.update(outcome="passed DEV", dev_regressions=[{"n": 1}, {"n": 2}])
    write_json(path, [attempt] * 10)
    history = pilot.history_for([path])
    assert len(history) == 8
    assert history[0].dev_regressions == [{"n": 1}]


def test_followup_reserves_verification_and_caps_total(pilot, tmp_path):
    path = tmp_path / "account.sqlite"
    req = {"model": "claude-haiku-5-5", "max_tokens": 2000}
    account = pilot.Generations(path, "gen4")
    with account.db:
        account.db.executemany(
            "insert into calls(stage,cost) values(?,?)",
            [("search", pilot.PRIOR), ("gen1", pilot.FOLLOWUP_PRIOR - pilot.PRIOR), ("gen4", 1.2)],
        )
    with pytest.raises(SpendLimitReached):
        account.reserve(req)
    pilot.Generations(path, "gen5").reserve(req)
    verify = pilot.Generations(path, "verify")
    verify.reserve(req)
    with verify.db:
        verify.db.execute("insert into calls(stage,cost) values('verify',0.639)")
    with pytest.raises(SpendLimitReached):
        verify.reserve(req)
    with verify.db:
        verify.db.execute("insert into calls(stage,cost) values('gen6',2.4)")
    with pytest.raises(SpendLimitReached):
        pilot.Generations(path, "gen6").reserve(req)
