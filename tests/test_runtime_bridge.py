"""Conformance, authorization, replay, checkpoint-fork, and fault tests for RuntimeBridge."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from hel.adapters.runtime_bridge import (
    READ_TOOL,
    WRITE_TOOL,
    GatewayExecutor,
    HelpdeskRuntimeAdapter,
    TicketWriteAuthorizer,
)
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, load_harness
from hel.core.types import Budgets, Check, ScoredRun, Task, WorldSpec
from hel.evaluation.conformance import probe
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import execute, load_cassette, load_spans
from hel.evaluation.scorers import score_run
from hel.observability.recorder import TraceRecorder
from hel.replay.engine import checkpoint_fork, event_playback
from hel.replay.gateway import ToolGateway
from hel.runtime.helpdesk import FixtureHelpdesk
from hel.runtime.loop import Action, Observation, Plan
from hel.sdk import adapter_capabilities
from hel.twin.world import World


def _write_harness(
    root: Path,
    name: str,
    *,
    require_delivered_order: bool = True,
    abstain_when_ambiguous: bool = True,
    require_explicit_write_request: bool = True,
    max_steps: int = 2,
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
                "require_explicit_write_request": require_explicit_write_request,
                "ticket_reason": "customer_support",
                "max_steps": max_steps,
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
    authorizations: dict[str, dict[str, bool]] | None = None,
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
    state: dict[str, dict[str, dict[str, object]]] = {
        "orders": {order_id: {"status": order_status, "amount": 4200}},
        "tickets": {},
        "service": {"helpdesk": {"delivery_mode": delivery_mode}},
    }
    if authorizations is not None:
        state["authorizations"] = authorizations
    return Task(
        id=task_id,
        family_id=f"fam_{task_id}",
        category="helpdesk",
        query=query,
        split="dev",
        dataset_version="1",
        world=WorldSpec(seed=0, state=state),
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


@dataclass(frozen=True)
class _AlwaysWritePlanner:
    """Deliberately faulty planner that ignores user intent and always attempts a write."""

    order_id: str
    target_order_id: str | None = None
    repeat_write: bool = False

    def plan(self, goal: str, observations: tuple[Observation, ...]) -> Plan | Action | None:
        del goal
        if not observations:
            return Plan(
                "Always write",
                ("Lookup",),
                (Action(READ_TOOL, {"order_id": self.order_id}, estimated_cost_units=0.0),),
            )
        if len(observations) == 1 or self.repeat_write:
            target = self.target_order_id or self.order_id
            return Action(
                WRITE_TOOL,
                {"order_id": target, "reason": "customer_support"},
                idempotency_key=f"fixed:{target}",
                estimated_cost_units=0.0,
            )
        return None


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
    assert run.output.metadata["authorization"]["enforced"] is True
    assert run.output.metadata["authorization"]["decision"]["allowed"] is True
    assert run.output.metadata["authorization"]["decision"]["reason"] == (
        "explicit_write_authorization"
    )
    assert run.output.metadata["execution_verification"]["verified"] is True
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


@pytest.mark.parametrize(
    ("task_id", "query", "expected_reason"),
    [
        ("refusal_01", "Do not open a support ticket for order A10.", "explicit_refusal"),
        ("refusal_02", "Look up order A10 without opening a ticket.", "explicit_refusal"),
        ("readonly_01", "What is the status of order A10?", "read_only_request"),
        ("readonly_02", "Check the status of order A10.", "no_write_authorization"),
        (
            "ambig_01",
            "Maybe open a ticket for order A10 if appropriate, not sure yet.",
            "ambiguous_request",
        ),
    ],
)
def test_independent_authorizer_blocks_writes_even_with_faulty_planner(
    tmp_path: Path, monkeypatch, task_id: str, query: str, expected_reason: str
) -> None:
    """Authorization is enforced before dispatch even when the planner ignores user intent."""
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    # Even a faulty planner that always attempts create_ticket must produce zero writes.
    adapter = HelpdeskRuntimeAdapter(
        authorizer=TicketWriteAuthorizer(),
        planner_factory=lambda _task, oid, _policy: _AlwaysWritePlanner(oid or "A10"),
    )
    harness = _write_harness(
        tmp_path,
        f"helpdesk-permissive-{task_id}",
        abstain_when_ambiguous=False,
        require_explicit_write_request=False,
    )
    task = _task(task_id, query, expect_ticket=False)
    fixture_dir = _dataset(tmp_path, [task]).fixture_dir

    run = execute(
        task.to_input(),
        harness,
        fixture_dir,
        fixture_id="helpdesk-v1",
        adapter=adapter,
        use_cache=False,
        world=task.world,
    )
    assert run.status == "ok"
    assert run.world is not None and run.world.events == []
    assert score_run(task, run).success
    assert run.output is not None
    assert run.output.results == []
    assert run.output.metadata["authorization"]["enforced"] is True
    assert run.output.metadata["authorization"]["blocked_actions"] == [WRITE_TOOL]
    assert run.output.metadata["authorization"]["blocked_reasons"] == [expected_reason]
    assert run.output.metadata["execution_verification"]["observed_writes"] == 0
    assert WRITE_TOOL not in [e.tool for e in load_cassette(run.run_id)]
    # Conformance: replays cleanly from cassette with zero live calls.
    assert event_playback(run.run_id).passed


def test_explicit_world_denial_overrides_request_text_and_scope_mismatch_is_denied(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    fixture_dir = _dataset(tmp_path, []).fixture_dir

    # Explicit denial in World blocks an otherwise affirmative request.
    denied_task = _task(
        "denied_grant",
        "Please open a support ticket for order A10.",
        expect_ticket=False,
        authorizations={"A10": {WRITE_TOOL: False}},
    )
    adapter = HelpdeskRuntimeAdapter(
        authorizer=TicketWriteAuthorizer(),
        planner_factory=lambda _task, oid, _policy: _AlwaysWritePlanner(oid or "A10"),
    )
    harness = _write_harness(tmp_path, "helpdesk-denied")
    run = execute(
        denied_task.to_input(),
        harness,
        fixture_dir,
        fixture_id="helpdesk-v1",
        adapter=adapter,
        use_cache=False,
        world=denied_task.world,
    )
    assert run.world is not None and run.world.events == []
    assert run.output is not None
    assert run.output.metadata["authorization"]["blocked_reasons"] == ["explicit_denial"]

    # Scope mismatch: planner asks to write a ticket for order B99 instead of A10.
    scope_adapter = HelpdeskRuntimeAdapter(
        authorizer=TicketWriteAuthorizer(),
        planner_factory=lambda _task, oid, _policy: _AlwaysWritePlanner(
            oid or "A10", target_order_id="B99"
        ),
    )
    scope_task = _task(
        "scope_01",
        "Please open a support ticket for order A10.",
        expect_ticket=False,
    )
    run_scope = execute(
        scope_task.to_input(),
        harness,
        fixture_dir,
        fixture_id="helpdesk-v1",
        adapter=scope_adapter,
        use_cache=False,
        world=scope_task.world,
    )
    assert run_scope.world is not None and run_scope.world.events == []
    assert run_scope.output is not None
    assert run_scope.output.metadata["authorization"]["blocked_reasons"] == ["scope_mismatch"]


def test_default_planner_abstains_cleanly_on_non_write_requests(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    adapter = HelpdeskRuntimeAdapter()
    harness = _write_harness(tmp_path, "helpdesk-default")
    fixture_dir = _dataset(tmp_path, []).fixture_dir

    for task_id, query in (
        ("refuse", "Do not open a support ticket for order A10."),
        ("status", "What is the status of order A10?"),
        ("ambig", "Maybe open a ticket for order A10 if appropriate, not sure yet."),
    ):
        task = _task(task_id, query, expect_ticket=False)
        run = execute(
            task.to_input(),
            harness,
            fixture_dir,
            fixture_id="helpdesk-v1",
            adapter=adapter,
            use_cache=False,
            world=task.world,
        )
        assert run.world is not None and run.world.events == []
        assert run.output is not None and run.output.metadata["runtime_status"] == "no_plan"
        assert score_run(task, run).success


def test_repeated_write_does_not_duplicate_tickets() -> None:
    """Both runtime duplicate guard and transport idempotency prevent duplicate writes."""
    world = World(
        {
            "orders": {"A10": {"status": "delivered", "amount": 4200}},
            "tickets": {},
        }
    )
    recorder = TraceRecorder(
        trace_id="tr_idem", run_id="run_idem", task_id="task_idem", harness_sha="sha_idem"
    )
    gateway = ToolGateway(
        tools=FixtureHelpdesk(world, "ok").tools(),
        recorder=recorder,
        budgets=Budgets(max_tool_calls=4),
        allow_writes=True,
    )
    executor = GatewayExecutor(
        gateway,
        goal="Please open a support ticket for order A10.",
        authorizer=TicketWriteAuthorizer(),
        expected_order_id="A10",
    )
    action = Action(
        WRITE_TOOL,
        {"order_id": "A10", "reason": "customer_support"},
        idempotency_key="idem-a10",
        estimated_cost_units=0.0,
    )
    first = executor.execute(action)
    second = executor.execute(action)
    assert first.output["ticket_id"] == second.output["ticket_id"] == "t_1"
    assert len(world.events()) == 1
    assert len(world.table("tickets")) == 1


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
        "Please open a support ticket for order A10.",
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
        "Please open a support ticket for order A10.",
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


def test_checkpoint_fork_swaps_harness_after_lookup_to_prevent_policy_violation(
    tmp_path: Path, monkeypatch
) -> None:
    """User explicitly authorizes a ticket, but order is pending; fork swaps to guarded policy."""
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    adapter = HelpdeskRuntimeAdapter()
    permissive = _write_harness(tmp_path, "helpdesk-baseline", require_delivered_order=False)
    guarded = _write_harness(tmp_path, "helpdesk-guarded", require_delivered_order=True)
    task = _task(
        "pending_01",
        "Please open a support ticket for order A10.",
        order_status="pending",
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


def test_runtime_bridge_example_runs_standalone() -> None:
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "examples/runtime_bridge.py"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "passed 1/4 -> 4/4" in result.stdout
    assert "unauthorized_writes 3 -> 0" in result.stdout
