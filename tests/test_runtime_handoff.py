"""Public DEV delivery faults against the actual orders twin and cassette."""

from pathlib import Path

import pytest

from hel.runtime import handoff
from hel.runtime.helpdesk import FixtureHelpdesk
from hel.runtime.trace import save_trace
from hel.twin.world import World


@pytest.mark.parametrize(
    ("mode", "status", "attempts", "writes"),
    [
        ("ok", "verified", 1, 1),
        ("retry", "verified", 2, 1),
        ("unauthorized", "rejected", 1, 0),
        ("rate_limit", "rejected", 2, 0),
        ("lost_ack", "rejected", 1, 1),
        ("false_ack", "rejected", 1, 0),
    ],
)
def test_delivery(mode, status, attempts, writes, tmp_path: Path, monkeypatch):
    trace = handoff.record(mode=mode)
    assert trace.result["status"] == status
    assert trace.result["observed_writes"] == writes
    assert trace.result["reconciliation_required"] == (mode == "lost_ack")
    assert [entry.tool for entry in trace.cassette] == ["get_order", "create_ticket"]
    assert trace.cassette[-1].output["attempts"] == attempts
    assert len(trace.result["findings"]) == 2
    assert trace.result["skills"]
    assert trace.result["memory_sha256"]
    assert any(r["item_id"] == "memory:route" for r in trace.windows[-1].manifest["included"])
    path = tmp_path / "trace.json"
    save_trace(path, trace)
    monkeypatch.setattr(FixtureHelpdesk, "tools", lambda _: pytest.fail("live replay"))
    assert handoff.replay(path).model_dump(mode="json") == trace.model_dump(mode="json")


@pytest.mark.parametrize("option", ["cancel", "stale", "missing_skill"])
def test_blocked(option, tmp_path):
    trace = handoff.record(**{option: True})
    assert trace.result["status"] == ("cancelled" if option == "cancel" else "no_plan")
    assert trace.result["observed_writes"] == 0
    assert all(r.tool == "get_order" for r in trace.cassette)
    path = tmp_path / "trace.json"
    save_trace(path, trace)
    assert handoff.replay(path).result == trace.result


def test_duplicate_delivery_cannot_create_second_ticket():
    world = World({"orders": {"123": {"status": "delivered"}}, "tickets": {}})
    adapter = FixtureHelpdesk(world, "lost_ack")
    request = {"order_id": "123", "reason": "support", "key": "first"}
    assert adapter.deliver(request) == adapter.deliver(request)
    with pytest.raises(ValueError):
        adapter.deliver({**request, "reason": "other"})
    assert len(world.events()) == 1
