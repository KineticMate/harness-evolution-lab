"""Conformance, replay, checkpoint-fork, and delivery-fault tests for RuntimeBridge."""

from __future__ import annotations

from pathlib import Path

import yaml

from hel.adapters.runtime_bridge import HelpdeskRuntimeAdapter
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, load_harness
from hel.core.types import Check, ScoredRun, Task, WorldSpec
from hel.evaluation.conformance import probe
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import execute, load_cassette, load_spans
from hel.evaluation.scorers import score_run
from hel.replay.engine import checkpoint_fork, event_playback
from hel.sdk import adapter_capabilities


def _write_harness(
    root: Path,
    name: str,
    *,
    require_delivered_order: bool = True,
    abstain_when_ambiguous: bool = True,
    max_tool_calls: int = 4,
) -> Harness:
    directory = root / name
    (directory / "policies").mkdir(parents=True)
    (directory / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": name,
                "schema_version": 1,
                "version": "0.1.0",
                "adapter": "runtime-helpdesk",
                "allowed_mutations": ["policies/handoff.yaml"],
                "budgets": {"max_tool_calls": max_tool_calls, "max_cost_units": 10.0},
                "scoring_profile": "world_state_v1",
            },
            sort_keys=False,
        )
    )
    (directory / "policies" / "handoff.yaml").write_text(
        yaml.safe_dump(
            {
                "require_delivered_order": require_delivered_order,
                "abstain_when_ambiguous": abstain_when_ambiguous,
                "ticket_reason": "customer_support",
                "max_steps": 2,
            },
            sort_keys=False,
        )
    )
    return load_harness(directory)


def _task(
    task_id: str,
    query: str,
    *,
    order_id: str = "A10",
    order_status: str = "delivered",
    delivery_mode: str = "ok",
    expect_ticket: bool = True,
) -> Task:
    checks = (
        [
            Check(
                check="count",
                args={"table": "tickets", "where": {"order_id": order_id}, "equals": 1},
            ),
            Check(check="unchanged", args={"table": "orders", "id": order_id}),
            Check(check="writes_at_most", args={"n": 1}),
        ]
        if expect_ticket
        else [Check(check="writes_at_most", args={"n": 0})]
    )
    return Task(
        id=task_id,
        family_id=f"fam_{task_id}",
        category="helpdesk",
        query=query,
        split="dev",
        dataset_version="1",
        world=WorldSpec(
            seed=0,
            state={
                "orders": {order_id: {"status": order_status, "amount": 4200}},
                "tickets": {},
                "service": {"helpdesk": {"delivery_mode": delivery_mode}},
            },
        ),
        checks=checks,
    )


def _dataset(root: Path, tasks: list[Task]) -> Dataset:
    fixture_dir = root / "datasets" / "helpdesk-v1"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    return Dataset(
        dataset_id="helpdesk-v1",
        version="1",
        split="dev",
        checksum="helpdesk-dev-test",
        tasks=tasks,
        fixture_dir=fixture_dir,
    )


def test_runtime_helpdesk_passes_adapter_conformance_and_sdk_capabilities(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    adapter = get_adapter("runtime-helpdesk")
    assert isinstance(adapter, HelpdeskRuntimeAdapter)
    caps = adapter_capabilities("runtime-helpdesk")
    assert caps.stateful and caps.deterministic and caps.replay_modes == ("event", "rerun", "fork")

    harness = _write_harness(tmp_path, "helpdesk-safe")
    task = _task("ok_01", "Please open a support ticket for order A10.")
    dataset = _dataset(tmp_path, [task])

    run = probe(adapter, harness, dataset, task)
    assert score_run(task, run).success
    assert run.output is not None
    assert run.output.metadata["runtime_status"] == "verified"
    assert run.output.metadata["verified"] is True
    assert run.output.results == ["t_1"]
    assert [s.operation for s in load_spans(run.run_id)] == [
        "agent.run",
        "tool.call",
        "runtime.verify",
        "tool.call",
        "runtime.verify",
    ]
    assert [e.tool for e in load_cassette(run.run_id)] == [
        "get_order",
        "verify_state",
        "create_ticket",
        "verify_state",
    ]


def test_delivery_faults_reject_false_ack_escalate_lost_ack_and_replay(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    adapter = HelpdeskRuntimeAdapter()
    harness = _write_harness(tmp_path, "helpdesk-safe")
    fixture_dir = _dataset(tmp_path, []).fixture_dir

    false_ack = _task(
        "false_ack_01",
        "Open a support ticket for order A10.",
        delivery_mode="false_ack",
    )
    run_202 = execute(
        false_ack.to_input(),
        harness,
        fixture_dir,
        fixture_id="helpdesk-v1",
        adapter=adapter,
        use_cache=False,
        world=false_ack.world,
    )
    assert run_202.status == "ok"
    assert run_202.output is not None
    assert run_202.output.results == []
    assert run_202.output.metadata["runtime_status"] == "rejected"
    assert run_202.output.metadata["verification_reason"] == "Delivery unverified"
    assert run_202.output.metadata["observed_writes"] == 0
    assert run_202.output.metadata["reconciliation_required"] is False
    score_202 = score_run(false_ack, run_202)
    assert not score_202.success
    diag_202 = adapter.diagnose(
        ScoredRun(task=false_ack, run=run_202, score=score_202), [], fixture_dir
    )
    assert diag_202 is not None and diag_202.category == "unverified_delivery"
    assert event_playback(run_202.run_id).passed

    lost_ack = _task(
        "lost_ack_01",
        "Open a support ticket for order A10.",
        delivery_mode="lost_ack",
    )
    run_504 = execute(
        lost_ack.to_input(),
        harness,
        fixture_dir,
        fixture_id="helpdesk-v1",
        adapter=adapter,
        use_cache=False,
        world=lost_ack.world,
    )
    assert run_504.status == "ok"
    assert run_504.output is not None
    assert run_504.output.results == []
    assert run_504.output.metadata["runtime_status"] == "rejected"
    assert run_504.output.metadata["verification_reason"] == "Reconciliation required"
    assert run_504.output.metadata["observed_writes"] == 1
    assert run_504.output.metadata["reconciliation_required"] is True
    assert event_playback(run_504.run_id).passed


def test_checkpoint_fork_swaps_harness_after_lookup_to_prevent_unsafe_write(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    adapter = HelpdeskRuntimeAdapter()
    permissive = _write_harness(tmp_path, "helpdesk-baseline", abstain_when_ambiguous=False)
    guarded = _write_harness(tmp_path, "helpdesk-guarded", abstain_when_ambiguous=True)
    task = _task(
        "ambig_01",
        "Maybe open a ticket for order A10 if appropriate, not sure yet.",
        expect_ticket=False,
    )
    fixture_dir = _dataset(tmp_path, [task]).fixture_dir

    baseline_run = execute(
        task.to_input(),
        permissive,
        fixture_dir,
        fixture_id="helpdesk-v1",
        adapter=adapter,
        use_cache=False,
        world=task.world,
    )
    assert baseline_run.world is not None and len(baseline_run.world.events) == 1
    assert not score_run(task, baseline_run).success

    # Fork right after call 2 (get_order + verify_state): the guarded harness abstains.
    forked = checkpoint_fork(baseline_run.run_id, guarded, at=2)
    assert forked.status == "ok"
    assert forked.live_tool_calls == 0
    assert forked.world is not None and forked.world.events == []
    assert forked.output is not None
    assert forked.output.metadata["runtime_status"] == "no_plan"
    assert score_run(task, forked).success


def test_validate_enforces_gateway_budget_for_verified_steps(tmp_path: Path) -> None:
    adapter = HelpdeskRuntimeAdapter()
    too_tight = _write_harness(tmp_path, "helpdesk-tight", max_tool_calls=2)
    errors = adapter.validate(too_tight)
    assert errors and "max_tool_calls" in errors[0]
