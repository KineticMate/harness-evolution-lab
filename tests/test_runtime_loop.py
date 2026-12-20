from __future__ import annotations

from collections.abc import Mapping

from hel.runtime.loop import (
    Action,
    ActionKind,
    ActionReceipt,
    AgentRuntime,
    Capability,
    Plan,
    RunStatus,
    RuntimeLimits,
    Verification,
)


class QueuePlanner:
    def __init__(self, actions: list[Action | None]) -> None:
        self._actions = iter(actions)

    def plan(self, goal: str, observations: tuple[object, ...]) -> Action | None:
        return next(self._actions)


class ScriptedExecutor:
    def __init__(self, outputs: Mapping[str, Mapping[str, object]]) -> None:
        self.outputs = outputs
        self.calls: list[Action] = []

    def execute(self, action: Action) -> Mapping[str, object]:
        self.calls.append(action)
        return self.outputs[action.name]


class ScriptedVerifier:
    def __init__(self, verdicts: list[Verification]) -> None:
        self._verdicts = iter(verdicts)
        self.calls = 0

    def verify(self, goal: str, observations: tuple[object, ...]) -> Verification:
        self.calls += 1
        return next(self._verdicts)


def test_runtime_returns_verified_only_after_independent_verification() -> None:
    action = Action("record", {"id": "42"})
    executor = ScriptedExecutor({"record": {"saved": True}})
    verifier = ScriptedVerifier([Verification(passed=True, terminal=True, reason="stored")])

    result = AgentRuntime(QueuePlanner([action]), executor, verifier, max_steps=2).run("store it")

    assert result.status is RunStatus.VERIFIED
    assert result.verification == Verification(passed=True, terminal=True, reason="stored")
    assert result.observations[0].output == {"saved": True}
    assert executor.calls == [action]
    assert verifier.calls == 1


def test_runtime_rejects_a_claim_when_verifier_does_not_confirm_it() -> None:
    action = Action("claim_complete")
    verifier = ScriptedVerifier(
        [Verification(passed=False, terminal=True, reason="missing record")]
    )

    result = AgentRuntime(
        QueuePlanner([action]), ScriptedExecutor({"claim_complete": {"claimed": True}}), verifier
    ).run("save a record")

    assert result.status is RunStatus.REJECTED
    assert result.verification is not None
    assert result.verification.reason == "missing record"


def test_runtime_stops_after_its_bound_when_verification_stays_open() -> None:
    verifier = ScriptedVerifier(
        [
            Verification(passed=False, terminal=False, reason="need more work"),
            Verification(passed=False, terminal=False, reason="need more work"),
        ]
    )
    executor = ScriptedExecutor({"read": {"value": "pending"}})

    result = AgentRuntime(
        QueuePlanner([Action("read"), Action("read")]), executor, verifier, max_steps=2
    ).run("finish safely")

    assert result.status is RunStatus.EXHAUSTED
    assert len(result.observations) == 2
    assert len(executor.calls) == 2


def test_runtime_fails_closed_when_an_action_raises() -> None:
    class BrokenExecutor:
        def execute(self, action: Action) -> Mapping[str, object]:
            raise RuntimeError("network unavailable")

    result = AgentRuntime(
        QueuePlanner([Action("write")]),
        BrokenExecutor(),
        ScriptedVerifier([]),
    ).run("change state")

    assert result.status is RunStatus.EXECUTION_FAILED
    assert result.error == "executor failed: RuntimeError"


def test_runtime_fails_closed_for_malformed_planner_or_verifier_results() -> None:
    class MalformedPlanner:
        def plan(self, goal: str, observations: tuple[object, ...]) -> object:
            return "write"

    class MalformedVerifier:
        def verify(self, goal: str, observations: tuple[object, ...]) -> object:
            return "complete"

    invalid_action = AgentRuntime(
        MalformedPlanner(),  # type: ignore[arg-type]
        ScriptedExecutor({}),
        ScriptedVerifier([]),
    ).run("change state")
    invalid_verification = AgentRuntime(
        QueuePlanner([Action("read")]),
        ScriptedExecutor({"read": {}}),
        MalformedVerifier(),  # type: ignore[arg-type]
    ).run("read state")

    assert invalid_action.status is RunStatus.PLANNING_FAILED
    assert invalid_verification.status is RunStatus.VERIFICATION_FAILED


def test_runtime_rejects_non_integer_or_nonpositive_step_bounds() -> None:
    planner = QueuePlanner([])
    executor = ScriptedExecutor({})
    verifier = ScriptedVerifier([])

    for bound in (0, -1, True, 1.5):
        try:
            AgentRuntime(planner, executor, verifier, max_steps=bound)  # type: ignore[arg-type]
        except ValueError:
            continue
        raise AssertionError(f"accepted invalid bound {bound!r}")


def test_strict_runtime_requires_declared_plan_capability_receipt_and_write_key() -> None:
    class Planner:
        def plan(self, goal: str, observations: tuple[object, ...]) -> Plan:
            return Plan(
                "record created",
                ("stored row exists",),
                (Action("write", {"id": "42"}, "write-42", 0.5),),
            )

    class Executor:
        def execute(self, action: Action) -> ActionReceipt:
            return ActionReceipt(
                action.name, {"id": "42"}, cost_units=0.5, idempotency_key="write-42"
            )

    result = AgentRuntime(
        Planner(),
        Executor(),
        ScriptedVerifier([Verification(True, True, "stored")]),
        limits=RuntimeLimits(
            max_steps=2,
            max_actions=2,
            max_cost_units=1.0,
            require_declared_plan=True,
            require_cost_estimate=True,
        ),
        capabilities=(Capability("write", ActionKind.WRITE, max_cost_units=0.5),),
    ).run("record")

    assert result.status is RunStatus.VERIFIED
    assert result.cost_units == 0.5
    assert result.plan is not None
    assert result.observations[0].receipt is not None


def test_strict_runtime_denies_missing_key_and_reused_or_changed_retry_key() -> None:
    limits = RuntimeLimits(max_steps=3, max_actions=3, max_retries=1)
    caps = (Capability("write", ActionKind.WRITE),)
    missing = AgentRuntime(
        QueuePlanner([Action("write")]),
        ScriptedExecutor({"write": {}}),
        ScriptedVerifier([]),
        limits=limits,
        capabilities=caps,
    ).run("write")
    assert missing.status is RunStatus.CAPABILITY_DENIED

    class Receipts:
        def execute(self, action: Action) -> ActionReceipt:
            return ActionReceipt(action.name, {}, idempotency_key=action.idempotency_key)

    changed = AgentRuntime(
        QueuePlanner(
            [
                Action("write", {"id": "1"}, "key"),
                Action("write", {"id": "2"}, "key", retry=True),
            ]
        ),
        Receipts(),
        ScriptedVerifier(
            [
                Verification(False, False, "continue"),
                Verification(False, False, "continue"),
            ]
        ),
        limits=limits,
        capabilities=caps,
    ).run("write")
    assert changed.status is RunStatus.DUPLICATE_ACTION
    assert len(changed.observations) == 1


def test_runtime_stops_before_estimated_budget_and_charges_actual_overrun() -> None:
    limits = RuntimeLimits(
        max_steps=2, max_actions=2, max_cost_units=1.0, require_cost_estimate=True
    )
    blocked = AgentRuntime(
        QueuePlanner([Action("read", estimated_cost_units=1.1)]),
        ScriptedExecutor({"read": {}}),
        ScriptedVerifier([]),
        limits=limits,
    ).run("read")
    assert blocked.status is RunStatus.BUDGET_EXHAUSTED
    assert not blocked.observations

    class Overrun:
        def execute(self, action: Action) -> ActionReceipt:
            return ActionReceipt("read", {}, cost_units=1.1)

    overrun = AgentRuntime(
        QueuePlanner([Action("read", estimated_cost_units=0.5)]),
        Overrun(),
        ScriptedVerifier([]),
        limits=limits,
    ).run("read")
    assert overrun.status is RunStatus.BUDGET_EXHAUSTED
    assert overrun.cost_units == 1.1
    assert len(overrun.observations) == 1


def test_runtime_does_not_verify_when_receipt_exceeds_capability_budget() -> None:
    class OverBudgetExecutor:
        def execute(self, action: Action) -> ActionReceipt:
            return ActionReceipt(
                action.name,
                {"saved": True},
                cost_units=0.75,
                idempotency_key=action.idempotency_key,
            )

    verifier = ScriptedVerifier([Verification(True, True, "stored")])
    result = AgentRuntime(
        QueuePlanner([Action("write", {"id": "42"}, "write-42", 0.5)]),
        OverBudgetExecutor(),
        verifier,
        capabilities=(Capability("write", ActionKind.WRITE, max_cost_units=0.5),),
    ).run("record")

    assert result.status is RunStatus.BUDGET_EXHAUSTED
    assert result.error == "receipt exceeds capability budget"
    assert result.cost_units == 0.75
    assert len(result.observations) == 1
    assert verifier.calls == 0


def test_runtime_checks_cancellation_timeout_and_serializes_stable_evidence() -> None:
    cancelled = AgentRuntime(
        QueuePlanner([Action("read")]),
        ScriptedExecutor({"read": {}}),
        ScriptedVerifier([]),
        is_cancelled=lambda: True,
    ).run("read")
    assert cancelled.status is RunStatus.CANCELLED

    ticks = iter((0.0, 0.02))
    timed_out = AgentRuntime(
        QueuePlanner([Action("read")]),
        ScriptedExecutor({"read": {}}),
        ScriptedVerifier([]),
        limits=RuntimeLimits(max_steps=1, max_actions=1, max_wall_time_ms=10),
        clock=lambda: next(ticks),
    ).run("read")
    assert timed_out.status is RunStatus.TIMED_OUT

    data = cancelled.to_dict()
    assert data["status"] == "cancelled"
    assert "elapsed" not in data
