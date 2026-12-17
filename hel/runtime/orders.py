"""Offline verified cancellation using a deterministic planner and the orders twin."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from hel.adapters.orders.domain import SCHEMAS, make_tools
from hel.core.types import Budgets, CassetteEntry, Task
from hel.core.util import sha256_file
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.runtime.context import ContextAssembler, ContextAssembly, ContextBudget, ContextItem
from hel.runtime.loop import (
    Action,
    ActionKind,
    ActionReceipt,
    AgentRuntime,
    Capability,
    Observation,
    Plan,
    RuntimeLimits,
    Verification,
)
from hel.runtime.tools import (
    FieldSpec,
    ReceiptStatus,
    ToolCall,
    ToolDeclaration,
    ToolEffect,
    ToolReceipt,
    ToolRegistry,
    ValueKind,
)
from hel.runtime.trace import Compatibility, Trace, Window, dev_input, digest, replay_trace
from hel.twin.world import World

GOAL = "Cancel pending order 1042 only."
POLICY = "Read the order first. Cancel only a pending order. Never refund."


READ = Action("get_order", {"order_id": "1042"}, estimated_cost_units=0.0)
CANCEL = Action(
    "cancel_order",
    {"order_id": "1042"},
    idempotency_key="demo:1042:cancel",
    estimated_cost_units=0.0,
)
PLAN = Plan(GOAL, ("One cancellation event for order 1042", "Order status is cancelled"), (READ,))
LIMITS = RuntimeLimits(
    max_steps=2, max_actions=2, require_cost_estimate=True, require_declared_plan=True
)
SCOPE = "demo:1042"
CAPABILITIES = (
    Capability("get_order", ActionKind.READ, 0.0),
    Capability("cancel_order", ActionKind.WRITE, 0.0),
)
REGISTRY = ToolRegistry(
    tuple(
        ToolDeclaration(
            name=cap.name,
            version="1",
            effect=ToolEffect(cap.kind.value),
            capability=cap.name,
            allowed_scopes=frozenset({SCOPE}),
            input_schema=(FieldSpec("order_id", ValueKind.STRING),)
            + ((FieldSpec("key", ValueKind.STRING),) if cap.kind is ActionKind.WRITE else ()),
            output_schema=(
                FieldSpec("id", ValueKind.STRING),
                FieldSpec("status", ValueKind.STRING),
            ),
            idempotency_field="key" if cap.kind is ActionKind.WRITE else None,
            verifier_hook="CheckCancellation",
        )
        for cap in CAPABILITIES
    )
)


def false_receipt(args: dict[str, Any]) -> dict[str, Any]:
    """Report success without committing the promised change."""
    return {
        "output": {"id": args["order_id"], "status": "cancelled"},
        "latency_ms": 0.0,
        "cost_units": 0.0,
    }


def gateway_for(
    world: World, faulty: bool, prior: Trace | None, checkpoints: list[dict[str, Any]]
) -> ToolGateway:
    def capture(entry: CassetteEntry) -> None:
        if prior is not None:
            snapshot = prior.checkpoints[entry.seq - 1]
            world.restore(snapshot["state"], snapshot["events"])
        checkpoints.append({"state": world.snapshot(), "events": world.events()})

    tools = make_tools(world) if prior is None else {}
    if faulty and prior is None:
        tools["cancel_order"] = Tool("cancel_order", false_receipt, writes=True)
    return ToolGateway(
        tools={name: tool for name, tool in tools.items() if name in ("get_order", "cancel_order")},
        mode="replay" if prior is not None else "live",
        cassette=prior.cassette if prior is not None else None,
        after_call=capture,
        recorder=TraceRecorder(
            trace_id="offline", run_id="orders-demo", task_id="1042", harness_sha="fixture"
        ),
        budgets=Budgets(max_tool_calls=2),
        allow_writes=True,
    )


@dataclass
class OrderPlanner:
    assembler: ContextAssembler
    windows: list[ContextAssembly]

    def plan(self, goal: str, observations: tuple[Observation, ...]) -> Action | Plan | None:
        required: tuple[ContextItem, ...] = (
            ContextItem("policy", POLICY, "orders-policy", "trusted"),
            ContextItem(
                "tools",
                "get_order@1 read, cancel_order@1 write",
                "registry:" + str(REGISTRY.manifest()["sha256"]),
                "trusted",
            ),
            ContextItem("task", goal, "request", "untrusted"),
        )
        if observations:
            required += (
                ContextItem(
                    "order",
                    json.dumps(dict(observations[-1].output), sort_keys=True),
                    "get_order",
                    "untrusted",
                ),
            )
        window = self.assembler.assemble(
            required, (ContextItem("history", "Previous case. " * 60, "archive", "untrusted"),)
        )
        self.windows.append(window)
        data = {item.item_id: item.content for item in window.untrusted}
        if data["task"] != GOAL:
            return None
        if "order" not in data:
            return PLAN
        order = json.loads(data["order"])
        if order.get("id") == "1042" and order.get("status") == "pending":
            return CANCEL
        return None


@dataclass
class OrderExecutor:
    gateway: ToolGateway

    def execute(self, action: Action) -> ActionReceipt:
        if action.arguments.get("order_id") != "1042":
            raise ValueError("outside fixture scope")
        args = dict(action.arguments)
        if action.idempotency_key:
            args["key"] = action.idempotency_key
        decl = REGISTRY.validate(ToolCall(action.name, "1", SCOPE, action.name, args))
        output = self.gateway.call(action.name, dict(action.arguments))
        REGISTRY.validate_output(decl, ToolReceipt(ReceiptStatus.SUCCESS, output))
        return ActionReceipt(action.name, output, idempotency_key=action.idempotency_key)


@dataclass
class CheckCancellation:
    world: World
    findings: list[Verification] = field(default_factory=list)

    def verify(self, goal: str, observations: tuple[Observation, ...]) -> Verification:
        finding = self._check(goal, observations)
        self.findings.append(finding)
        return finding

    def _check(self, goal: str, observations: tuple[Observation, ...]) -> Verification:
        events = self.world.events()
        order = self.world.get("orders", "1042")
        if len(observations) == 1:
            if events or not order or order["status"] != "pending":
                return Verification(False, True, "Order is ineligible or read changed state")
            return Verification(False, False, "Awaiting cancellation")
        ok = (
            goal == GOAL
            and len(events) == 1
            and events[0]["operation"] == "cancel_order"
            and events[0]["id"] == "1042"
            and events[0]["before"]["status"] == "pending"
            and order == {**events[0]["before"], "status": "cancelled"}
        )
        return Verification(
            ok, True, "Cancellation verified" if ok else "Missing or unexpected write"
        )


SOURCES = frozenset(
    {"orders-policy", "request", "get_order", "registry:" + str(REGISTRY.manifest()["sha256"])}
)


def compatibility(scenario: dict[str, Any]) -> Compatibility:
    return Compatibility.current(
        tools=[SCHEMAS, REGISTRY.manifest()],
        fixture=[sha256_file(Path(__file__)), scenario],
        inputs=[GOAL, POLICY],
    )


def record(
    *,
    faulty: bool = False,
    status: str = "pending",
    max_chars: int = 1024,
    prior: Trace | None = None,
) -> Trace:
    if type(faulty) is not bool or status not in ("pending", "paid") or type(max_chars) is not int:
        raise ValueError("invalid scenario")
    scenario = {"faulty": faulty, "status": status, "max_chars": max_chars}
    task = dev_input(
        Task(
            id="1042",
            family_id="cancel",
            category="orders",
            query=GOAL,
            split="dev",
            dataset_version="example-v1",
        )
    )
    world = World({"orders": {"1042": {"status": status}}})
    checkpoints: list[dict[str, Any]] = []
    gateway = gateway_for(world, faulty, prior, checkpoints)
    planner = OrderPlanner(ContextAssembler(ContextBudget(max_chars)), [])
    verifier = CheckCancellation(world)
    result = AgentRuntime(
        planner,
        OrderExecutor(gateway),
        verifier,
        limits=LIMITS,
        capabilities=CAPABILITIES,
    ).run(task.query)
    windows = [Window.capture(w) for w in planner.windows]
    return Trace(
        compatibility=compatibility(scenario),
        scenario=scenario,
        result={
            **result.to_dict(),
            "findings": [asdict(v) for v in verifier.findings],
            "tool_registry": REGISTRY.manifest(),
            "limits": LIMITS.to_dict(),
        },
        windows=windows,
        cassette=gateway.recorded,
        checkpoints=checkpoints,
        context_digest=digest([w.sha256 for w in windows]),
    )


def replay(path: Path, *, allowed_sources: frozenset[str] = SOURCES) -> Trace:
    from hel.runtime.trace import inspect_trace

    scenario = inspect_trace(path).get("scenario", {})
    if not isinstance(scenario, dict) or set(scenario) != {"faulty", "status", "max_chars"}:
        raise ValueError("missing or invalid scenario")
    return replay_trace(
        path,
        compatibility(scenario),
        allowed_sources=allowed_sources & SOURCES,
        reproduce=lambda prior: record(**scenario, prior=prior),
    )


def summary(trace: Trace) -> dict[str, Any]:
    return {
        "status": trace.result["status"].upper(),
        "calls": [entry.tool for entry in trace.cassette],
        "writes": len(trace.checkpoints[-1]["events"]) if trace.checkpoints else 0,
        "manifests": [w.sha256 for w in trace.windows],
        "context_chars": [w.chars for w in trace.windows],
        "omitted": [[i["item_id"] for i in w.manifest["omitted"]] for w in trace.windows],
    }


def run_demo(
    *, faulty: bool = False, status: str = "pending", max_chars: int = 1024
) -> dict[str, Any]:
    return summary(record(faulty=faulty, status=status, max_chars=max_chars))
