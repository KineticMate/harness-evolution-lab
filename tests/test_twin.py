"""P3: stateful digital twin, state-based scoring, write isolation, checkpoint_fork."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest
import yaml

from hel.adapters.orders import scenarios
from hel.adapters.orders.agent import FLOW, OrdersAdapter
from hel.adapters.orders.domain import make_tools
from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.control.policy import load_gate
from hel.core.harness import load_harness
from hel.core.types import Budgets, Check, Task
from hel.core.util import read_json
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import (
    evaluate,
    execute,
    load_cassette,
    load_spans,
    load_world,
    run_dir,
)
from hel.evaluation.scorers import score_run
from hel.evolution.evidence import analyze
from hel.evolution.proposer import ProposerContext
from hel.evolution.round import evolve
from hel.observability.recorder import TraceRecorder
from hel.replay.engine import checkpoint_fork, event_playback
from hel.replay.gateway import ToolDenied, ToolGateway
from hel.twin.flow import coverage, path_of
from hel.twin.world import World

ACTIONS = "policies/actions.yaml"
DATASET = "orders-v1"


@pytest.fixture(scope="module")
def orders_dev(lab: Path):
    return load_dataset(DATASET, "dev")


@pytest.fixture()
def orders_dir(lab: Path) -> Path:
    return lab / "harnesses" / "orders-agent"


@pytest.fixture()
def orders(orders_dir: Path):
    return load_harness(orders_dir)


@pytest.fixture()
def orders_variant(orders_dir: Path, tmp_path: Path):
    """Factory: the baseline orders harness with some keys of actions.yaml changed."""

    def make(**sections: dict[str, object] | str):
        target = tmp_path / f"orders-{len(list(tmp_path.iterdir()))}"
        shutil.copytree(orders_dir, target)
        actions = yaml.safe_load((target / ACTIONS).read_text())
        for key, value in sections.items():
            actions[key] = {**actions[key], **value} if isinstance(value, dict) else value
        (target / ACTIONS).write_text(yaml.safe_dump(actions))
        return load_harness(target)

    return make


def task(dataset, category: str, index: int = 0) -> Task:
    return [t for t in dataset.tasks if t.category == category][index]


def run(t: Task, harness, dataset, **kwargs):
    return execute(
        t.to_input(),
        harness,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        world=t.world,
        use_cache=False,
        **kwargs,
    )


# ---------------------------------------------------------------- world


def test_world_commit_records_events_and_restore_resets():
    world = World({"orders": {"1": {"status": "paid"}}})
    world.commit("cancel_order", {"table": "orders", "id": "1", "set": {"status": "cancelled"}})
    world.commit("create_ticket", {"table": "tickets", "id": "t_1", "insert": {"order_id": "1"}})
    assert world.get("orders", "1") == {"status": "cancelled"}
    assert [(e["operation"], e["before"]) for e in world.events()] == [
        ("cancel_order", {"status": "paid"}),
        ("create_ticket", None),
    ]
    world.restore({"orders": {"1": {"status": "paid"}}})
    assert world.get("orders", "1") == {"status": "paid"} and world.events() == []


def test_snapshots_are_copies_not_views():
    world = World({"orders": {"1": {"status": "paid"}}})
    snapshot = world.snapshot()
    snapshot["orders"]["1"]["status"] = "hacked"
    assert world.get("orders", "1") == {"status": "paid"}


def test_scenario_checks_come_from_a_registry_never_from_code():
    with pytest.raises(ValueError, match="unknown check"):
        Check(check="__import__('os').system('true')")


# ---------------------------------------------------------------- state-based scoring


def test_multi_operation_scenario_is_scored_from_the_final_state(orders_dev, orders_variant):
    t = task(orders_dev, "cancel_refund")
    captured = [p for p, r in t.world.state["payments"].items() if r["status"] == "captured"]
    assert captured, "this scenario needs a captured payment to refund"
    fixed = orders_variant(cancel={"refund_payments": True})
    result = run(t, fixed, orders_dev)
    operations = [e["operation"] for e in result.world.events]
    assert operations[0] == "cancel_order" and "refund_payment" in operations
    assert score_run(t, result).success

    # The baseline cancels but keeps the money: the final state says so.
    naive = orders_variant(cancel={"refund_payments": False})
    score = score_run(t, run(t, naive, orders_dev))
    assert not score.success
    assert any("refunded" in f for f in score.failed_checks)


def test_refund_of_the_wrong_payment_fails(orders_dev, orders_variant):
    t = next(
        x
        for x in orders_dev.tasks
        if x.category == "duplicate_charge" and x.query.startswith("I was charged twice")
    )
    wrong = run(t, orders_variant(duplicate_charge={"refund": "earliest"}), orders_dev)
    right = run(t, orders_variant(duplicate_charge={"refund": "all_but_first"}), orders_dev)
    assert len(wrong.world.events) == len(right.world.events) == 1  # same amount of work
    assert not score_run(t, wrong).success
    assert score_run(t, right).success


def test_claims_in_the_output_do_not_count(orders_dev, orders):
    """Scoring ignores what the agent reports; only the world counts."""
    t = task(orders_dev, "cancel_refund")
    result = run(t, orders, orders_dev)
    forged = result.model_copy(
        update={
            "output": result.output.model_copy(
                update={"results": list(t.world.state["payments"]), "metadata": {"done": True}}
            )
        }
    )
    assert score_run(t, forged).success == score_run(t, result).success is False


# ---------------------------------------------------------------- reproducibility, isolation


def test_same_seed_gives_the_same_world_and_build_is_deterministic():
    options = {"copies": 3}
    assert scenarios.build_world("duplicate_charge", options, 42) == scenarios.build_world(
        "duplicate_charge", options, 42
    )
    assert scenarios.build_world("duplicate_charge", options, 42) != scenarios.build_world(
        "duplicate_charge", options, 43
    )
    assert scenarios.build() == scenarios.build()


def test_no_effect_carries_between_runs(orders_dev, orders_variant):
    t = task(orders_dev, "cancel_refund")
    before = copy.deepcopy(t.world.model_dump())
    harness = orders_variant(cancel={"refund_payments": True})
    first, second = run(t, harness, orders_dev), run(t, harness, orders_dev)
    assert t.world.model_dump() == before  # the task's world is never mutated
    assert first.world == second.world
    assert load_world(first.run_id)["checkpoints"][0]["state"] == t.world.state


# ---------------------------------------------------------------- write safety, replay


def test_write_tools_are_denied_unless_the_mode_allows_writes(orders_dev):
    t = task(orders_dev, "return_refund")
    world = World(t.world.state)
    payment = next(iter(t.world.state["payments"]))
    recorder = TraceRecorder(trace_id="tr_x", run_id="run_x", task_id=t.id, harness_sha="x")
    gateway = ToolGateway(tools=make_tools(world), recorder=recorder, budgets=Budgets())
    assert gateway.call("get_order", {"order_id": "0"})["error"] == "not_found"  # reads work
    with pytest.raises(ToolDenied):
        gateway.call("refund_payment", {"payment_id": payment})
    assert world.events() == []


def test_replaying_a_run_with_writes_performs_no_write(orders_dev, orders, monkeypatch):
    t = task(orders_dev, "return_refund")
    original = run(t, orders, orders_dev)
    assert any(e["operation"] == "refund_payment" for e in original.world.events)

    def no_tools(*args, **kwargs):
        raise AssertionError("event playback must not build tools")

    monkeypatch.setattr(OrdersAdapter, "tools", no_tools)
    result = event_playback(original.run_id)
    assert result.passed and result.live_tool_calls == 0
    replay = read_json(run_dir(result.replay_run) / "run.json")
    assert replay["world"] is None  # no world was even built


# ---------------------------------------------------------------- checkpoint_fork


def test_checkpoint_fork_resumes_on_a_copy_with_another_harness(orders_dev, orders_variant):
    t = task(orders_dev, "cancel_refund")
    naive = orders_variant(cancel={"refund_payments": False})
    original = run(t, naive, orders_dev)
    assert [e["operation"] for e in original.world.events] == ["cancel_order"]
    recorded = copy.deepcopy(load_world(original.run_id))

    fixed = orders_variant(cancel={"refund_payments": True})
    fork = checkpoint_fork(original.run_id, fixed, at=2)  # after get_order, cancel_order
    assert fork.status == "ok" and fork.mode == "checkpoint_fork"
    assert fork.tool_calls - fork.live_tool_calls == 2  # the prefix came from the cassette
    ops = [e["operation"] for e in fork.world.events]
    assert ops[0] == "cancel_order" and ops.count("cancel_order") == 1  # not repeated
    assert score_run(t, fork).success and not score_run(t, original).success
    assert load_world(original.run_id) == recorded  # the source run is untouched
    assert load_world(fork.run_id)["forked_from"] == {"run": original.run_id, "at": 2}


def test_fork_fails_when_the_new_harness_diverges_before_the_checkpoint(orders_dev, orders_variant):
    t = next(
        x
        for x in orders_dev.tasks
        if x.category == "duplicate_charge" and x.query.startswith("I was charged twice")
    )
    earliest = run(t, orders_variant(duplicate_charge={"refund": "earliest"}), orders_dev)
    latest = orders_variant(duplicate_charge={"refund": "latest"})
    diverged = checkpoint_fork(earliest.run_id, latest, at=3)  # call 3 was the refund
    assert diverged.status == "error" and "before the fork checkpoint" in (diverged.error or "")
    resumed = checkpoint_fork(earliest.run_id, latest, at=2)
    assert resumed.status == "ok" and score_run(t, resumed).success


def test_fork_fails_when_the_new_harness_stops_before_the_checkpoint(orders_dev, orders_variant):
    t = task(orders_dev, "cancel_refund")
    full = run(t, orders_variant(cancel={"refund_payments": True}), orders_dev)
    assert score_run(t, full).success
    naive = orders_variant(cancel={"refund_payments": False})
    assert not score_run(t, run(t, naive, orders_dev)).success
    # The restored world already holds the refund; a harness that never makes that
    # call must not be credited with it.
    fork = checkpoint_fork(full.run_id, naive, at=full.tool_calls)
    assert fork.status == "error" and "diverged" in (fork.error or "")


def test_fork_does_not_refire_faults_that_fired_in_the_prefix(orders_dev, orders_variant):
    harness = orders_variant(retry={"max_retries": 2})
    t = next(
        x
        for x in orders_dev.tasks
        if x.category == "transient_error" and x.world.perturbations[0].times == 2
    )
    source = run(t, harness, orders_dev)
    assert source.status == "ok" and score_run(t, source).success
    calls = load_cassette(source.run_id)
    first_fault = next(e.seq for e in calls if isinstance(e.output, dict) and "error" in e.output)
    fork = checkpoint_fork(source.run_id, harness, at=first_fault)
    assert fork.status == "ok" and score_run(t, fork).success
    assert fork.tool_calls == source.tool_calls  # the same harness reproduces its run


# ---------------------------------------------------------------- perturbations, coverage


def test_transient_errors_need_a_retry_policy(orders_dev, orders_variant):
    t = next(
        x
        for x in orders_dev.tasks
        if x.category == "transient_error" and x.world.perturbations[0].times == 1
    )
    gave_up = run(t, orders_variant(retry={"max_retries": 0}), orders_dev)
    assert gave_up.output.metadata["gave_up"] and not score_run(t, gave_up).success
    retried = run(t, orders_variant(retry={"max_retries": 1}), orders_dev)
    assert score_run(t, retried).success


def test_flow_coverage_reports_visited_and_untested_edges(orders_dev, orders, orders_variant):
    def report(harness):
        scored = evaluate(harness, orders_dev)
        return coverage(FLOW, {s.task.id: path_of(s.run, load_spans(s.run.run_id)) for s in scored})

    naive = report(orders)
    assert naive.unexpected_edges == []
    assert ("list_payments", "list_payments") in naive.untested_edges  # never retries
    retrying = report(orders_variant(retry={"max_retries": 2}))
    for retry_edge in (("get_order", "get_order"), ("list_payments", "list_payments")):
        assert retry_edge in naive.untested_edges and retry_edge not in retrying.untested_edges


# ---------------------------------------------------------------- diagnosis and evolution


def test_diagnostics_name_the_failure_from_the_state(orders_dev, orders):
    failures, evidence = analyze(orders, orders_dev, evaluate(orders, orders_dev), OrdersAdapter())
    by_category = {f.category for f in failures}
    assert {"wrong_target_write", "missing_write", "tool_error_unhandled"} <= by_category
    proposals = HeuristicOrdersProposer().propose(
        ProposerContext(
            evidence=evidence,
            manifest=orders.manifest,
            base_harness_sha=orders.sha,
            mutable_files={p: orders.files[p] for p in orders.manifest.allowed_mutations},
        ),
        count=10,
    )
    mechanisms = {p.mechanism for p in proposals}
    assert {"refund_after_cancel", "retry_retryable_errors"} <= mechanisms
    assert all(set(p.edits) <= set(orders.manifest.allowed_mutations) for p in proposals)


def test_evolution_improves_the_twin_agent_through_the_gates(lab, orders, orders_dev):
    selection = load_dataset(DATASET, "selection")
    result = evolve(
        orders, orders_dev, selection, HeuristicOrdersProposer(), load_gate(), max_rounds=4
    )
    assert result.final.sha != orders.sha
    assert result.cumulative is not None and result.cumulative.delta_pp > 0
    assert not result.cumulative.critical_regressions
