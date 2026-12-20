"""P18 capability boundaries and state-aware tool plan execution."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from hel.runtime.tools import (
    FieldSpec,
    PlanStatus,
    ReceiptStatus,
    RetryClass,
    StateCondition,
    ToolCall,
    ToolContractError,
    ToolDeclaration,
    ToolEffect,
    ToolPlanRunner,
    ToolPlanStep,
    ToolReceipt,
    ToolRefused,
    ToolRegistry,
    ValueKind,
)


def declaration(
    name: str = "update",
    *,
    effect: ToolEffect = ToolEffect.WRITE,
    reversible: bool = False,
    compensation_tool: str | None = None,
    rate_limit: int = 3,
) -> ToolDeclaration:
    fields: tuple[FieldSpec, ...] = (FieldSpec("id", ValueKind.STRING),)
    if effect is ToolEffect.WRITE:
        fields = (*fields, FieldSpec("idempotency_key", ValueKind.STRING))
    return ToolDeclaration(
        name=name,
        version="v1",
        effect=effect,
        capability=f"orders.{name}",
        allowed_scopes=frozenset({"workspace/a"}),
        input_schema=fields,
        output_schema=(FieldSpec("ok", ValueKind.BOOLEAN),),
        rate_limit=rate_limit,
        idempotency_field="idempotency_key" if effect is ToolEffect.WRITE else None,
        verifier_hook="check-order",
        reversible=reversible,
        compensation_tool=compensation_tool,
    )


def call(name: str = "update", *, key: str = "key-1") -> ToolCall:
    arguments: dict[str, object] = {"id": "42"}
    if name != "read":
        arguments["idempotency_key"] = key
    return ToolCall(name, "v1", "workspace/a", f"orders.{name}", arguments)


class ScriptedExecutor:
    def __init__(self, receipts: list[ToolReceipt], state: Mapping[str, object]) -> None:
        self.receipts = iter(receipts)
        self.state = dict(state)
        self.calls: list[ToolCall] = []
        self.reads = 0

    def invoke(self, requested: ToolCall) -> ToolReceipt:
        self.calls.append(requested)
        return next(self.receipts)

    def read_state(self, scope: str) -> Mapping[str, object]:
        assert scope == "workspace/a"
        self.reads += 1
        return dict(self.state)


def step(
    requested: ToolCall | None = None,
    *,
    retry: RetryClass = RetryClass.NEVER,
    postconditions: tuple[StateCondition, ...] = (StateCondition("order.status", "done"),),
    compensation: ToolCall | None = None,
) -> ToolPlanStep:
    return ToolPlanStep(
        requested or call(),
        preconditions=(StateCondition("order.status", "pending"),),
        postconditions=postconditions,
        retry=retry,
        compensation=compensation,
    )


def test_registry_rejects_unknown_versions_capabilities_scopes_and_schema() -> None:
    registry = ToolRegistry((declaration(),))
    registry.validate(call())
    with pytest.raises(ToolRefused, match="unreviewed"):
        registry.validate(ToolCall("update", "v2", "workspace/a", "orders.update", {}))
    with pytest.raises(ToolRefused, match="capability"):
        registry.validate(ToolCall("update", "v1", "workspace/a", "wrong", {}))
    with pytest.raises(ToolRefused, match="scope"):
        registry.validate(ToolCall("update", "v1", "workspace/b", "orders.update", {}))
    with pytest.raises(ToolRefused, match="required"):
        registry.validate(ToolCall("update", "v1", "workspace/a", "orders.update", {"id": "42"}))
    with pytest.raises(ToolRefused, match="invalid"):
        registry.validate(
            ToolCall(
                "update",
                "v1",
                "workspace/a",
                "orders.update",
                {"id": 42, "idempotency_key": "k"},
            )
        )


def test_write_declarations_require_idempotency_and_reversible_compensation() -> None:
    with pytest.raises(ToolContractError, match="idempotency"):
        ToolDeclaration(
            "write",
            "v1",
            ToolEffect.WRITE,
            "write",
            frozenset({"x"}),
            input_schema=(FieldSpec("id", ValueKind.STRING),),
        )
    with pytest.raises(ToolContractError, match="compensation"):
        declaration(reversible=True)


def test_registry_manifest_is_stable_and_has_no_implementation() -> None:
    first = ToolRegistry((declaration("z"), declaration("a"))).manifest()
    second = ToolRegistry((declaration("a"), declaration("z"))).manifest()
    assert first == second
    assert first["schema"] == "runtime-tools-v1"
    declarations = cast(list[dict[str, object]], first["declarations"])
    assert [item["name"] for item in declarations] == ["a", "z"]


def test_unknown_write_does_not_retry_and_exposes_state_for_reconciliation() -> None:
    executor = ScriptedExecutor(
        [ToolReceipt(ReceiptStatus.TIMEOUT_UNKNOWN)], {"order": {"status": "pending"}}
    )
    result = ToolPlanRunner(ToolRegistry((declaration(),)), executor).run((step(),))
    assert result.status is PlanStatus.RECONCILIATION_REQUIRED
    assert result.completed_steps == 0
    assert len(executor.calls) == 1
    assert result.reconciliation_state == {"order": {"status": "pending"}}


def test_unknown_write_matching_state_still_requires_reconciliation() -> None:
    class ChangedStateExecutor(ScriptedExecutor):
        def read_state(self, scope: str) -> Mapping[str, object]:
            self.reads += 1
            return {"order": {"status": "pending" if self.reads == 1 else "done"}}

    executor = ChangedStateExecutor([ToolReceipt(ReceiptStatus.TIMEOUT_UNKNOWN)], {})
    result = ToolPlanRunner(ToolRegistry((declaration(),)), executor).run((step(),))
    assert result.status is PlanStatus.RECONCILIATION_REQUIRED
    assert result.completed_steps == 1
    assert result.detail == "unknown_write_outcome_matches_postcondition"


def test_write_executor_exception_is_an_unknown_outcome_without_exception_text() -> None:
    class BrokenExecutor(ScriptedExecutor):
        def invoke(self, requested: ToolCall) -> ToolReceipt:
            raise RuntimeError("credential=secret")

    executor = BrokenExecutor([], {"order": {"status": "pending"}})
    result = ToolPlanRunner(ToolRegistry((declaration(),)), executor).run((step(),))
    assert result.status is PlanStatus.RECONCILIATION_REQUIRED
    assert "secret" not in result.detail


def test_unknown_write_after_retry_is_still_reconciled_without_third_call() -> None:
    executor = ScriptedExecutor(
        [
            ToolReceipt(ReceiptStatus.TIMEOUT_BEFORE_WRITE),
            ToolReceipt(ReceiptStatus.TIMEOUT_UNKNOWN),
        ],
        {"order": {"status": "pending"}},
    )
    result = ToolPlanRunner(ToolRegistry((declaration(rate_limit=2),)), executor).run(
        (step(retry=RetryClass.IDEMPOTENT_WRITE),)
    )
    assert result.status is PlanStatus.RECONCILIATION_REQUIRED
    assert len(executor.calls) == 2


def test_retry_rereads_state_and_refuses_stale_write() -> None:
    class StaleExecutor(ScriptedExecutor):
        def read_state(self, scope: str) -> Mapping[str, object]:
            self.reads += 1
            if self.reads == 1:
                return {"order": {"status": "pending"}}
            return {"order": {"status": "changed"}}

    executor = StaleExecutor(
        [ToolReceipt(ReceiptStatus.TIMEOUT_BEFORE_WRITE)], {"order": {"status": "pending"}}
    )
    result = ToolPlanRunner(ToolRegistry((declaration(rate_limit=2),)), executor).run(
        (step(retry=RetryClass.IDEMPOTENT_WRITE),)
    )
    assert result.status is PlanStatus.FAILED
    assert len(executor.calls) == 1
    assert result.detail == "retry_not_safe"


def test_write_step_needs_state_postcondition_and_duplicate_key_is_refused() -> None:
    registry = ToolRegistry((declaration(),))
    executor = ScriptedExecutor(
        [ToolReceipt(ReceiptStatus.SUCCESS, {"ok": True})], {"order": {"status": "done"}}
    )
    no_check = ToolPlanStep(call(), postconditions=())
    assert ToolPlanRunner(registry, executor).run((no_check,)).status is PlanStatus.FAILED

    class TransitionExecutor(ScriptedExecutor):
        def read_state(self, scope: str) -> Mapping[str, object]:
            self.reads += 1
            if self.reads in (1, 3):
                return {"order": {"status": "pending"}}
            return {"order": {"status": "done"}}

    executor = TransitionExecutor(
        [ToolReceipt(ReceiptStatus.SUCCESS, {"ok": True})], {"order": {"status": "done"}}
    )
    runner = ToolPlanRunner(registry, executor)
    result = runner.run((step(call(key="same")), step(call(key="same"))))
    assert result.status is PlanStatus.FAILED
    assert result.detail == "tool_refused"
    assert len(executor.calls) == 1


def test_precondition_failure_does_not_spend_a_write_idempotency_key() -> None:
    class MutableStateExecutor(ScriptedExecutor):
        def invoke(self, requested: ToolCall) -> ToolReceipt:
            receipt = super().invoke(requested)
            self.state = {"order": {"status": "done"}}
            return receipt

        def read_state(self, scope: str) -> Mapping[str, object]:
            self.reads += 1
            return dict(self.state)

    executor = MutableStateExecutor(
        [ToolReceipt(ReceiptStatus.SUCCESS, {"ok": True})], {"order": {"status": "changed"}}
    )
    runner = ToolPlanRunner(ToolRegistry((declaration(),)), executor)
    attempted = step(call(key="deferred-write"))

    blocked = runner.run((attempted,))
    assert blocked.status is PlanStatus.FAILED
    assert blocked.detail == "precondition_failed"
    assert executor.calls == []

    executor.state = {"order": {"status": "pending"}}
    accepted = runner.run((attempted,))

    assert accepted.status is PlanStatus.VERIFIED
    assert [request.arguments["idempotency_key"] for request in executor.calls] == [
        "deferred-write"
    ]


def test_postcondition_failure_runs_declared_reversible_compensation() -> None:
    update = declaration("update", reversible=True, compensation_tool="undo")
    undo = declaration("undo")
    executor = ScriptedExecutor(
        [
            ToolReceipt(ReceiptStatus.SUCCESS, {"ok": True}),
            ToolReceipt(ReceiptStatus.SUCCESS, {"ok": True}),
        ],
        {"order": {"status": "pending"}},
    )
    result = ToolPlanRunner(ToolRegistry((update, undo)), executor).run(
        (step(compensation=call("undo", key="undo-1")),)
    )
    assert result.status is PlanStatus.COMPENSATED
    assert result.detail == "postcondition_failed"
    assert [request.name for request in executor.calls] == ["update", "undo"]


def test_compensation_failure_is_exposed_and_empty_plan_is_refused() -> None:
    update = declaration("update", reversible=True, compensation_tool="undo")
    undo = declaration("undo")
    executor = ScriptedExecutor(
        [ToolReceipt(ReceiptStatus.SUCCESS, {"ok": True}), ToolReceipt(ReceiptStatus.FAILURE)],
        {"order": {"status": "pending"}},
    )
    runner = ToolPlanRunner(ToolRegistry((update, undo)), executor)
    result = runner.run((step(compensation=call("undo", key="undo-1")),))
    assert result.status is PlanStatus.COMPENSATION_FAILED
    assert ToolPlanRunner(ToolRegistry((update,)), executor).run(()).status is PlanStatus.REFUSED


def test_malformed_write_receipt_needs_reconciliation():
    executor = ScriptedExecutor(
        [ToolReceipt(ReceiptStatus.SUCCESS, {"wrong": True})], {"order": {"status": "pending"}}
    )
    result = ToolPlanRunner(ToolRegistry((declaration(),)), executor).run((step(),))
    assert result.status is PlanStatus.RECONCILIATION_REQUIRED
    assert len(executor.calls) == 1


def test_compensation_receipt_cannot_hide_a_concurrent_state_change():
    class Concurrent(ScriptedExecutor):
        def invoke(self, requested: ToolCall) -> ToolReceipt:
            self.state["order"] = {"status": "changed"}
            return super().invoke(requested)

    executor = Concurrent(
        [ToolReceipt(ReceiptStatus.SUCCESS, {"ok": True})] * 2, {"order": {"status": "pending"}}
    )
    registry = ToolRegistry(
        (declaration("update", reversible=True, compensation_tool="undo"), declaration("undo"))
    )
    result = ToolPlanRunner(registry, executor).run(
        (step(compensation=call("undo", key="rollback")),)
    )
    assert result.status is PlanStatus.COMPENSATION_FAILED
    assert result.reconciliation_state == {"order": {"status": "changed"}}


def test_unavailable_state_after_write_requires_reconciliation():
    class Unavailable(ScriptedExecutor):
        def read_state(self, scope: str) -> Mapping[str, object]:
            if self.calls:
                raise TimeoutError
            return super().read_state(scope)

    for status in (ReceiptStatus.SUCCESS, ReceiptStatus.TIMEOUT_UNKNOWN):
        executor = Unavailable(
            [ToolReceipt(status, {"ok": True})], {"order": {"status": "pending"}}
        )
        result = ToolPlanRunner(ToolRegistry((declaration(),)), executor).run((step(),))
        assert result.status is PlanStatus.RECONCILIATION_REQUIRED
        assert len(executor.calls) == 1
