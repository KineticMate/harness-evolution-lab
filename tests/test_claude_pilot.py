import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from hel.control.spend import SpendLimitReached

spec = importlib.util.spec_from_file_location(
    "claude_pilot", Path(__file__).parents[1] / "scripts/claude_pilot.py"
)
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)
REQ = {"model": "claude-haiku-5-5", "max_tokens": 2000}


def test_persistent_shared_pilot_limit(tmp_path, monkeypatch):
    db = tmp_path / "test.sqlite"
    accounts = [pilot.Account(db, stage) for stage in pilot.LIMITS]
    monkeypatch.setattr(pilot, "TOTAL", 0.002)

    def admit(account):
        try:
            account.reserve(REQ)
        except SpendLimitReached:
            return False
        return True

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sum(pool.map(admit, accounts)) == 1
    assert not admit(pilot.Account(db, "orders"))


def test_usage_and_failed_attempts_survive_restart(tmp_path):
    db = tmp_path / "test.sqlite"
    account = pilot.Account(db, "search")

    def reply(**kwargs):
        return SimpleNamespace(
            model=kwargs["model"], usage=SimpleNamespace(input_tokens=50, output_tokens=10)
        )

    account.dispatch(reply, REQ)
    assert account.summary()["search"]["usage_usd"] == 0.00001

    def timeout(**kwargs):
        raise TimeoutError

    with pytest.raises(SpendLimitReached):
        account.dispatch(timeout, REQ)
    fresh = pilot.Account(db, "search")
    assert fresh.summary()["search"]["unresolved_usd"] > 0
    with pytest.raises(SpendLimitReached):
        fresh.reserve({**REQ, "model": "unpriced"})
