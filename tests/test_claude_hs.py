import importlib.util
from pathlib import Path

import pytest

from hel.control.spend import SpendLimitReached
from hel.evaluation.datasets import load_dataset


@pytest.fixture
def hs(monkeypatch):
    folder = Path(__file__).parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location("claude_hs", folder / "claude_hs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_sample(hs):
    tasks = load_dataset("search-v2", "selection").tasks
    selected = hs.sample(tasks)
    assert len(selected) == len({t.family_id for t in selected}) == 20
    assert len({t.category for t in selected}) == 10
    assert hs.sample(tasks[::-1]) == selected


def test_shared_cap(hs, tmp_path):
    db = tmp_path / "test.sqlite"
    first = hs.Comparison(db, "hs_s_base")
    second = hs.Comparison(db, "hs_s_g4")
    req = {"model": hs.MODELS["s"], "max_tokens": 2000}
    with pytest.raises(SpendLimitReached):
        first.reserve(req)
    with first.db:
        first.db.executemany(
            "insert into calls(stage,cost) values(?,?)", [("old", hs.PRIOR), ("hs_h_base", 1.31)]
        )
    first.reserve(req)
    with pytest.raises(SpendLimitReached):
        second.reserve(req)
    assert hs.PRIOR + hs.CAP <= 10
