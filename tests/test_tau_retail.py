"""tau-retail: the tau-bench retail domain, run by a scripted stand-in for the Agent SDK.

No test starts Claude Code: ``no_provider`` (conftest) makes the real agent factory
raise, and every test that runs the agent installs ``ScriptedRetailAgent``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hel.adapters.tau_retail import dataset as tau_dataset
from hel.adapters.tau_retail.agent import TauRetailSDKAdapter
from hel.adapters.tau_retail.domain import (
    TOOL_NAMES,
    calculate,
    catalog,
    initial_state,
    input_schemas,
    load,
    make_tools,
)
from hel.adapters.tau_retail.fake import ScriptedRetailAgent
from hel.core.adapter import get_adapter
from hel.core.harness import load_harness
from hel.evaluation.datasets import load_dataset, public_dir
from hel.evaluation.runner import evaluate, load_capsule
from hel.replay.engine import checkpoint_fork, event_playback
from hel.twin.world import World

DATASET = "tau-retail-v1"


@pytest.fixture(scope="module")
def tau_dev(lab: Path):
    return load_dataset(DATASET, "dev")


@pytest.fixture(scope="module")
def tau_selection(lab: Path):
    return load_dataset(DATASET, "selection")


@pytest.fixture()
def tau_harness(lab: Path):
    return load_harness(lab / "harnesses" / "tau-retail-agent")


@pytest.fixture()
def fresh_harness(lab: Path, tmp_path: Path):
    """A copy with its own SHA: recorded runs of other tests cannot stand in for it."""
    target = tmp_path / "tau-retail-copy"
    shutil.copytree(lab / "harnesses" / "tau-retail-agent", target)
    system = target / "prompts" / "system.md"
    system.write_text(system.read_text() + f"\n<!-- {tmp_path.name} -->\n")
    return load_harness(target)


@pytest.fixture()
def agent():
    adapter = get_adapter("tau-retail-sdk")
    previous = adapter.agent_fn  # type: ignore[attr-defined]
    adapter.agent_fn = ScriptedRetailAgent()  # type: ignore[attr-defined]
    yield adapter
    adapter.agent_fn = previous  # type: ignore[attr-defined]


def _world(user_id: str) -> tuple[World, dict[str, Any]]:
    world = World(initial_state(user_id, []))
    return world, make_tools(world, catalog())


# ------------------------------------------------------------------ data and domain


def test_splits_are_customer_disjoint_and_sealed_stays_outside(lab: Path) -> None:
    _, splits = tau_dataset.build()
    families = {s: {r["family_id"] for r in rows} for s, rows in splits.items()}
    assert not families["dev"] & families["selection"]
    assert not families["dev"] & families["sealed"]
    assert not families["selection"] & families["sealed"]
    test_ids = {r["id"] for r in splits["selection"] + splits["sealed"]}
    assert len(test_ids) == len(load("tasks_test")) == 115
    assert all(r["id"].startswith("tau-train-") for r in splits["dev"])
    assert not (public_dir(DATASET) / "sealed.jsonl").exists()


def test_every_task_has_state_checks(tau_dev, tau_selection) -> None:
    for task in tau_dev.tasks + tau_selection.tasks:
        names = [c.check for c in task.checks]
        assert task.world is not None
        assert "only_changed" in names or "writes_at_most" in names
    replies = [t for t in tau_selection.tasks if any(c.check == "reply_contains" for c in t.checks)]
    assert replies, "tau-bench test tasks with required outputs keep them"


def test_tools_follow_tau_bench_semantics() -> None:
    user_id = "yusuf_rossi_9620"
    world, tools = _world(user_id)
    call = lambda name, **kw: tools[name].fn(kw)["output"]["text"]  # noqa: E731
    assert call("find_user_id_by_name_zip", first_name="yusuf", last_name="ROSSI", zip="19122") == (
        user_id
    )
    assert call("find_user_id_by_email", email="nobody@example.com") == "Error: user not found"
    order_id = next(oid for oid, o in world.table("orders").items() if o["status"] == "delivered")
    assert call("cancel_pending_order", order_id=order_id, reason="no longer needed") == (
        "Error: non-pending order cannot be cancelled"
    )
    assert call("get_order_details", order_id="#W0000000") == "Error: order not found"
    assert world.events() == []
    assert calculate("(10 + 5) / 2") == "7.5"
    assert calculate("__import__('os')").startswith("Error")
    assert set(input_schemas()) == set(TOOL_NAMES) == set(tools)


def test_cancel_refunds_a_gift_card_at_once() -> None:
    users, orders = load("users"), load("orders")
    order_id, user_id = next(
        (oid, o["user_id"])
        for oid, o in sorted(orders.items())
        if o["status"] == "pending"
        and len(o["payment_history"]) == 1
        and "gift_card" in o["payment_history"][0]["payment_method_id"]
    )
    card = orders[order_id]["payment_history"][0]["payment_method_id"]
    before = users[user_id]["payment_methods"][card]["balance"]
    world, tools = _world(user_id)
    out = json.loads(
        tools["cancel_pending_order"].fn({"order_id": order_id, "reason": "ordered by mistake"})[
            "output"
        ]["text"]
    )
    assert out["status"] == "cancelled"
    amount = orders[order_id]["payment_history"][0]["amount"]
    after = world.get("users", user_id)["payment_methods"][card]["balance"]  # type: ignore[index]
    assert after == round(before + amount, 2)


# ------------------------------------------------------------------ adapter


def test_harness_validates_and_rejects_a_missing_tool(tau_harness, tmp_path: Path) -> None:
    adapter = TauRetailSDKAdapter()
    assert adapter.validate(tau_harness) == []
    broken = tmp_path / "broken"
    broken.mkdir()
    for rel, text in tau_harness.files.items():
        (broken / rel).parent.mkdir(parents=True, exist_ok=True)
        (broken / rel).write_text(text)
    tools = (broken / "prompts" / "tools.yaml").read_text().splitlines()
    (broken / "prompts" / "tools.yaml").write_text(
        "\n".join(line for line in tools if not line.startswith("think:"))
    )
    assert any("must describe exactly" in e for e in adapter.validate(load_harness(broken)))


def test_gold_agent_passes_every_dev_and_selection_task(agent, tau_harness, tau_dev, tau_selection):
    for data in (tau_dev, tau_selection):
        scored = evaluate(tau_harness, data)
        failed = [
            (s.task.id, s.run.error, s.score.failed_checks[:1])
            for s in scored
            if not s.score.success
        ]
        assert not failed, failed[:3]
        assert all(s.run.cost_units > 0 for s in scored)


def test_an_agent_that_never_writes_fails_and_is_diagnosed(agent, fresh_harness, tau_dev) -> None:
    agent.agent_fn = ScriptedRetailAgent(skip_writes=True)
    tasks = tau_dev.tasks[:6]
    scored = evaluate(fresh_harness, tau_dev, tasks)
    assert not any(s.score.success for s in scored)
    from hel.evaluation.runner import load_spans

    failure = agent.diagnose(scored[0], load_spans(scored[0].run.run_id), tau_dev.fixture_dir)
    assert failure is not None
    assert failure.category == "missing_write"
    assert "prompts/system.md" in agent.artifact_hints()[failure.category]


def test_a_reply_without_the_requested_value_fails(agent, fresh_harness, tau_selection) -> None:
    agent.agent_fn = ScriptedRetailAgent(say_outputs=False)
    task = next(
        t for t in tau_selection.tasks if any(c.check == "reply_contains" for c in t.checks)
    )
    (scored,) = evaluate(fresh_harness, tau_selection, [task])
    assert not scored.score.success
    assert all(f.startswith("reply_contains(") for f in scored.score.failed_checks)
    from hel.evaluation.runner import load_spans

    failure = agent.diagnose(scored, load_spans(scored.run.run_id), tau_selection.fixture_dir)
    assert failure is not None and failure.category == "missing_information"


def test_event_playback_is_refused_and_fork_replays_tools(agent, tau_harness, tau_dev) -> None:
    task = next(t for t in tau_dev.tasks if len(t.checks) > 1)
    (scored,) = evaluate(tau_harness, tau_dev, [task])
    assert scored.score.success
    playback = event_playback(scored.run.run_id)
    assert playback.unsupported
    assert not playback.passed
    assert playback.live_tool_calls == 0

    fork = checkpoint_fork(scored.run.run_id, tau_harness, 1)
    assert fork.status == "ok", fork.error
    assert fork.mode == "checkpoint_fork"
    assert load_capsule(fork.run_id).checkpoints is not None


def test_tests_never_start_claude_code(fresh_harness, tau_dev) -> None:
    adapter = get_adapter("tau-retail-sdk")
    assert adapter.agent_fn is None  # type: ignore[attr-defined]
    (scored,) = evaluate(fresh_harness, tau_dev, tau_dev.tasks[:1])
    assert scored.run.status == "error"
    assert "tests must not call the provider" in (scored.run.error or "")
