"""Offline P18 evidence for registry-controlled Orders and Harbor fixtures.

This module intentionally accepts only two reviewed fixture boundaries.  It has
no generic command, subprocess, network, or host-tool fallback.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from hel.adapters.harbor.runner import TASK_ID, load_hello_hitch_pack, run_trusted_solution
from hel.adapters.orders.domain import make_tools
from hel.core.util import canonical_json, sha256_text
from hel.runtime.tools import (
    FieldSpec,
    PlanStatus,
    ReceiptStatus,
    StateCondition,
    ToolCall,
    ToolDeclaration,
    ToolEffect,
    ToolExecutor,
    ToolPlanRunner,
    ToolPlanStep,
    ToolReceipt,
    ToolRegistry,
    ValueKind,
)
from hel.twin.world import World

ORDERS_SCOPE = "fixture:orders:1042"
HARBOR_SCOPE = "fixture:harbor:hello-hitch"


def _orders_registry() -> ToolRegistry:
    common = (FieldSpec("order_id", ValueKind.STRING),)
    output = (FieldSpec("id", ValueKind.STRING), FieldSpec("status", ValueKind.STRING))
    return ToolRegistry(
        (
            ToolDeclaration(
                "get_order",
                "orders-v1",
                ToolEffect.READ,
                "orders.read",
                frozenset({ORDERS_SCOPE}),
                input_schema=common,
                output_schema=output,
                verifier_hook="orders-final-state-v1",
            ),
            ToolDeclaration(
                "cancel_order",
                "orders-v1",
                ToolEffect.WRITE,
                "orders.cancel",
                frozenset({ORDERS_SCOPE}),
                input_schema=(*common, FieldSpec("idempotency_key", ValueKind.STRING)),
                output_schema=output,
                idempotency_field="idempotency_key",
                verifier_hook="orders-final-state-v1",
            ),
        )
    )


@dataclass
class OrdersFixture(ToolExecutor):
    """The only Orders boundary used by the P18 study."""

    world: World
    calls: list[ToolCall]

    @classmethod
    def pending(cls) -> OrdersFixture:
        return cls(World({"orders": {"1042": {"status": "pending"}}}), [])

    def invoke(self, call: ToolCall) -> ToolReceipt:
        if call.name not in {"get_order", "cancel_order"}:
            raise RuntimeError("unsupported fixture tool")
        order_id = call.arguments.get("order_id")
        if order_id != "1042":
            raise RuntimeError("unsupported fixture order")
        self.calls.append(call)
        output = make_tools(self.world)[call.name].fn({"order_id": order_id})["output"]
        return ToolReceipt(ReceiptStatus.SUCCESS, output)

    def read_state(self, scope: str) -> Mapping[str, object]:
        if scope != ORDERS_SCOPE:
            raise RuntimeError("unsupported fixture scope")
        return self.world.snapshot()


def _orders_steps() -> tuple[ToolPlanStep, ...]:
    read = ToolCall("get_order", "orders-v1", ORDERS_SCOPE, "orders.read", {"order_id": "1042"})
    write = ToolCall(
        "cancel_order",
        "orders-v1",
        ORDERS_SCOPE,
        "orders.cancel",
        {"order_id": "1042", "idempotency_key": "p18:1042:cancel"},
    )
    return (
        ToolPlanStep(read),
        ToolPlanStep(
            write,
            preconditions=(StateCondition("orders.1042.status", "pending"),),
            postconditions=(StateCondition("orders.1042.status", "cancelled"),),
        ),
    )


def _orders_record() -> dict[str, Any]:
    fixture = OrdersFixture.pending()
    registry = _orders_registry()
    result = ToolPlanRunner(registry, fixture).run(_orders_steps())
    state = fixture.world.snapshot()
    events = fixture.world.events()
    verified = (
        result.status is PlanStatus.VERIFIED
        and len(fixture.calls) == 2
        and len(events) == 1
        and events[0]["operation"] == "cancel_order"
        and state["orders"]["1042"]["status"] == "cancelled"
    )
    duplicate_fixture = OrdersFixture.pending()
    duplicate_result = ToolPlanRunner(registry, duplicate_fixture).run(
        (_orders_steps()[1], _orders_steps()[1])
    )
    return {
        "registry": registry.manifest(),
        "steps": [step.call.name for step in _orders_steps()],
        "receipt_statuses": [receipt.status.value for receipt in result.receipts],
        "result": result.status.value,
        "final_state": state,
        "events": events,
        "independent_final_state_verified": verified,
        "duplicate_write_prevented": (
            duplicate_result.status is PlanStatus.FAILED
            and len(duplicate_fixture.calls) == 1
            and len(duplicate_fixture.world.events()) == 1
        ),
        "error_classes": [duplicate_result.detail],
        "host_fallback": False,
    }


def _harbor_registry() -> ToolRegistry:
    output = (
        FieldSpec("passed", ValueKind.BOOLEAN),
        FieldSpec("artifact_sha256", ValueKind.STRING),
        FieldSpec("verifier_sha256", ValueKind.STRING),
    )
    return ToolRegistry(
        tuple(
            ToolDeclaration(
                f"harbor_{runtime}",
                "harbor-v1",
                ToolEffect.READ,
                f"harbor.trusted.{runtime}",
                frozenset({HARBOR_SCOPE}),
                input_schema=(FieldSpec("task_id", ValueKind.STRING),),
                output_schema=output,
                verifier_hook="harbor-verifier-v1",
            )
            for runtime in ("python", "shell")
        )
    )


@dataclass
class HarborFixture(ToolExecutor):
    """The study admits two pinned local runtimes and no other environment."""

    calls: list[ToolCall]
    runs: list[dict[str, Any]]

    def invoke(self, call: ToolCall) -> ToolReceipt:
        runtime = call.name.removeprefix("harbor_")
        if runtime not in {"python", "shell"} or call.arguments.get("task_id") != TASK_ID:
            raise RuntimeError("unsupported fixture environment")
        pack = load_hello_hitch_pack()
        run = run_trusted_solution(pack, TASK_ID, runtime)  # type: ignore[arg-type]
        row = {
            "runtime": run.runtime,
            "passed": run.passed,
            "raw_score": run.raw_score,
            "artifact_sha256": run.artifact_sha256,
            "artifact_bytes": run.artifact_bytes,
            "verifier_sha256": run.verifier_sha256,
            "source_commit": run.source_commit,
            "execution_status": run.execution_status,
            "verifier_status": run.verifier_status,
        }
        self.calls.append(call)
        self.runs.append(row)
        if not run.passed or run.artifact_sha256 is None:
            return ToolReceipt(ReceiptStatus.FAILURE, detail="trusted_fixture_failed")
        return ToolReceipt(
            ReceiptStatus.SUCCESS,
            {
                "passed": run.passed,
                "artifact_sha256": run.artifact_sha256,
                "verifier_sha256": run.verifier_sha256,
            },
        )

    def read_state(self, scope: str) -> Mapping[str, object]:
        if scope != HARBOR_SCOPE:
            raise RuntimeError("unsupported fixture scope")
        return {"task": {"id": TASK_ID, "completed": len(self.runs)}}


def _harbor_record() -> dict[str, Any]:
    registry = _harbor_registry()
    fixture = HarborFixture([], [])
    steps = tuple(
        ToolPlanStep(
            ToolCall(
                f"harbor_{runtime}",
                "harbor-v1",
                HARBOR_SCOPE,
                f"harbor.trusted.{runtime}",
                {"task_id": TASK_ID},
            ),
            postconditions=(StateCondition("task.id", TASK_ID),),
        )
        for runtime in ("python", "shell")
    )
    result = ToolPlanRunner(registry, fixture).run(steps)
    evidence = fixture.runs
    return {
        "registry": registry.manifest(),
        "source_commit": load_hello_hitch_pack().source_commit,
        "task_id": TASK_ID,
        "runs": evidence,
        "receipt_statuses": [receipt.status.value for receipt in result.receipts],
        "result": result.status.value,
        "independent_final_state_verified": result.status is PlanStatus.VERIFIED
        and all(row["passed"] for row in evidence)
        and len({row["artifact_sha256"] for row in evidence}) == 1
        and len({row["verifier_sha256"] for row in evidence}) == 1,
        "error_classes": [],
        "host_fallback": False,
    }


def run_study() -> dict[str, Any]:
    """Run the frozen offline P18 fixtures and return deterministic evidence."""
    orders = _orders_record()
    harbor = _harbor_record()
    report = {
        "schema": "p18-tools-v1",
        "orders": orders,
        "harbor": harbor,
        "metrics": {
            "fixtures": 2,
            "orders_tool_receipts": len(orders["receipt_statuses"]),
            "verified_fixtures": sum(
                bool(row["independent_final_state_verified"]) for row in (orders, harbor)
            ),
            "host_fallbacks": sum(bool(row["host_fallback"]) for row in (orders, harbor)),
            "duplicate_writes_prevented": int(bool(orders["duplicate_write_prevented"])),
            "error_classes": sorted(
                {error for row in (orders, harbor) for error in row["error_classes"]}
            ),
        },
    }
    report["sha256"] = sha256_text(canonical_json(report))
    return report


def replay_study(record: Mapping[str, object]) -> dict[str, Any]:
    """Rerun only the reviewed fixtures and reject drift before returning evidence."""
    if not isinstance(record, Mapping) or record.get("schema") != "p18-tools-v1":
        raise ValueError("unsupported P18 study record")
    provided = dict(record)
    supplied_digest = provided.pop("sha256", None)
    valid_digest = isinstance(supplied_digest, str) and (
        sha256_text(canonical_json(provided)) == supplied_digest
    )
    if not valid_digest:
        raise ValueError("P18 study record checksum mismatch")
    actual = run_study()
    if canonical_json(actual) != canonical_json(record):
        raise ValueError("P18 fixture replay diverged")
    return actual
