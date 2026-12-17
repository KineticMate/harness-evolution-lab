"""Offline checks for four-arm order experiments."""

import importlib.util
from pathlib import Path

import pytest

from hel.control.spend import SpendLimitReached


@pytest.fixture
def experiment(monkeypatch):
    folder = Path(__file__).parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location("orders_hs", folder / "orders_hs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_new_orders(experiment):
    tasks = experiment.tasks()
    assert len({t.query for t in tasks}) == len({t.id for t in tasks}) == 18
    assert len({t.category for t in tasks}) == 6
    for t in tasks:
        assert {c.check for c in t.checks} >= {
            "only_changed",
            "writes_at_most",
            "agent_writes_unique",
        }
        for c in t.checks:
            if c.check == "field_equals":
                assert t.world.state[c.args["table"]][c.args["id"]]["status"] != c.args["value"]


def test_orders_limit_includes_prior_search(experiment, tmp_path):
    db = tmp_path / "test.sqlite"
    arm = experiment.Budget(db, "oh_s_base")
    req = {"model": experiment.MODELS["s"], "max_tokens": 2000}
    with arm.db:
        arm.db.executemany(
            "insert into calls(stage,cost) values(?,?)",
            [("hs_h_base", arm.prior_usd), ("oh_h_alt", 0.59)],
        )
    arm.reserve(req)
    with pytest.raises(SpendLimitReached):
        experiment.Budget(db, "oh_s_alt").reserve(req)
