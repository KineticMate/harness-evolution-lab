"""Scripted (deterministic) support agent for the orders twin.

It turns a customer request into operations on the orders service: read the order,
read its payments, refund, cancel or escalate. It has no model, so the mechanics of
stateful evaluation, write isolation and ``checkpoint_fork`` are testable for free.
Its behaviour comes from two editable policy files:

``policies/intents.yaml``  phrase rules that map a request to an intent
``policies/actions.yaml``  what to do for each intent, and how to handle tool errors

The order id is read from the request by a fixed rule (a 4-6 digit number).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hel.adapters.orders import diagnostics, monitor
from hel.adapters.orders.domain import CANCELLABLE, domain_sha, make_tools
from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.core.util import sha256_file
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.twin.flow import FlowGraph
from hel.twin.world import World

INTENTS = "policies/intents.yaml"
ACTIONS = "policies/actions.yaml"

Intent = Literal["duplicate_charge", "cancel", "refund", "status"]
INTENT_NAMES: tuple[str, ...] = ("duplicate_charge", "cancel", "refund", "status")
ORDER_ID = re.compile(r"\b(\d{4,6})\b")


class _Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IntentRule(_Policy):
    intent: Intent
    any: list[str] = Field(min_length=1)


class IntentPolicy(_Policy):
    rules: list[IntentRule]


class RetryPolicy(_Policy):
    max_retries: int = Field(0, ge=0, le=3)  # extra attempts after a retryable tool error


class DuplicatePolicy(_Policy):
    # Which of several identical captured charges to refund.
    refund: Literal["earliest", "latest", "all_but_first", "all"] = "latest"


class CancelPolicy(_Policy):
    refund_payments: bool = True  # refund captured payments after cancelling
    when_not_cancellable: Literal["stop", "ticket"] = "ticket"


class ActionPolicy(_Policy):
    retry: RetryPolicy = RetryPolicy()
    duplicate_charge: DuplicatePolicy = DuplicatePolicy()
    cancel: CancelPolicy = CancelPolicy()
    on_unknown_order: Literal["stop", "ticket"] = "stop"


class _GiveUp(Exception):
    pass


def classify(query: str, policy: IntentPolicy) -> str | None:
    text = query.lower()
    for rule in policy.rules:
        if any(phrase.lower() in text for phrase in rule.any):
            return rule.intent
    return None


TOOLS = ("get_order", "list_payments", "refund_payment", "cancel_order", "create_ticket")
FLOW = FlowGraph(
    nodes=("entry", *(f"intent:{i}" for i in (*INTENT_NAMES, "none")), *TOOLS, "end"),
    edges=(
        *(("entry", f"intent:{i}") for i in (*INTENT_NAMES, "none")),
        ("intent:none", "end"),
        *((f"intent:{i}", "get_order") for i in INTENT_NAMES),
        ("get_order", "get_order"),  # retry
        ("get_order", "end"),  # status answered, unknown order, or gave up
        ("get_order", "list_payments"),
        ("get_order", "cancel_order"),
        ("get_order", "create_ticket"),  # cannot cancel, escalate
        ("cancel_order", "list_payments"),
        ("cancel_order", "end"),
        ("list_payments", "list_payments"),  # retry
        ("list_payments", "refund_payment"),
        ("list_payments", "end"),
        ("refund_payment", "refund_payment"),
        ("refund_payment", "end"),
        ("create_ticket", "end"),
    ),
)


class OrdersAdapter:
    agent_id = "orders"
    stateful = True
    deterministic = True
    repeats = 1
    max_workers = 1

    def _policies(self, harness: Harness) -> tuple[IntentPolicy, ActionPolicy]:
        return (
            IntentPolicy.model_validate(harness.yaml(INTENTS)),
            ActionPolicy.model_validate(harness.yaml(ACTIONS)),
        )

    def validate(self, harness: Harness) -> list[str]:
        try:
            self._policies(harness)
        except Exception as exc:
            return [str(exc)]
        return []

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        if world is None:
            raise ValueError("the orders agent needs a simulated world (task.world)")
        return make_tools(world)

    def fixture_sha(self, fixture_dir: Path) -> str:
        # The service contract on disk plus the code version of the simulated service.
        path = fixture_dir / "catalog.json"
        on_disk = sha256_file(path) if path.is_file() else "missing"
        return f"{on_disk[:32]}{domain_sha()[:32]}"

    def flow_graph(self) -> FlowGraph:
        return FLOW

    # ------------------------------------------------------------ agent

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        intents, actions = self._policies(harness)
        intent = classify(task.query, intents)
        match = ORDER_ID.search(task.query)
        order_id = match.group(1) if match else None
        written: list[str] = []
        notes: list[str] = []

        def call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            for _ in range(1 + actions.retry.max_retries):
                output = gateway.call(tool, args)
                if not output.get("retryable"):
                    return output
            notes.append(f"gave up on {tool} after {1 + actions.retry.max_retries} attempts")
            raise _GiveUp(tool)

        def write(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            output = call(tool, args)
            if "error" in output:
                notes.append(f"{tool} failed: {output['error']}")
            else:
                written.append(str(output["id"]))
            return output

        def captured(payments: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [p for p in payments if p.get("status") == "captured"]

        gave_up = False
        with recorder.span("agent.run", input={"query": task.query}) as root:
            try:
                if intent is not None and order_id is not None:
                    order = call("get_order", {"order_id": order_id})
                    if order.get("error") == "not_found":
                        notes.append("unknown order")
                        if task.task_id.startswith("orders_v3_"):
                            notes.append(f"Order {order_id} was not found")
                        if actions.on_unknown_order == "ticket":
                            write(
                                "create_ticket", {"order_id": order_id, "reason": "unknown order"}
                            )
                    elif intent == "duplicate_charge":
                        payments = call("list_payments", {"order_id": order_id})["payments"]
                        for p in self._duplicates(captured(payments), actions.duplicate_charge):
                            write("refund_payment", {"payment_id": p["id"]})
                    elif intent == "cancel":
                        if order.get("status") not in CANCELLABLE:
                            notes.append(f"order is {order.get('status')}, cannot cancel")
                            if actions.cancel.when_not_cancellable == "ticket":
                                write(
                                    "create_ticket",
                                    {
                                        "order_id": order_id,
                                        "reason": f"cancel requested, order {order.get('status')}",
                                    },
                                )
                        else:
                            write("cancel_order", {"order_id": order_id})
                            if actions.cancel.refund_payments:
                                payments = call("list_payments", {"order_id": order_id})
                                for p in captured(payments["payments"]):
                                    write("refund_payment", {"payment_id": p["id"]})
                    elif intent == "refund":
                        payments = call("list_payments", {"order_id": order_id})["payments"]
                        for p in captured(payments):
                            write("refund_payment", {"payment_id": p["id"]})
                    elif intent == "status" and task.task_id.startswith("orders_v3_"):
                        notes.append(f"Order {order_id} status is {order.get('status')}")
            except _GiveUp:
                gave_up = True
            metadata = {
                "intent": intent or "none",
                "order_id": order_id,
                "gave_up": gave_up,
                "notes": notes,
            }
            # v1 capsules hash their complete output. Keep that historical contract
            # byte-for-byte stable; v3 explicitly opts into reply-based checks.
            if task.task_id.startswith("orders_v3_"):
                metadata["reply"] = ". ".join(notes)
            output = AgentOutput(results=written, metadata=metadata)
            root.output = output.model_dump()
            return output

    @staticmethod
    def _duplicates(
        payments: list[dict[str, Any]], policy: DuplicatePolicy
    ) -> list[dict[str, Any]]:
        """Payments to refund among identical captured charges (same amount)."""
        groups: dict[Any, list[dict[str, Any]]] = {}
        for p in payments:  # already in created_at order
            groups.setdefault(p.get("amount"), []).append(p)
        chosen: list[dict[str, Any]] = []
        for group in groups.values():
            if len(group) < 2:
                continue
            if policy.refund == "earliest":
                chosen.append(group[0])
            elif policy.refund == "latest":
                chosen.append(group[-1])
            elif policy.refund == "all_but_first":
                chosen.extend(group[1:])
            else:
                chosen.extend(group)
        return chosen

    # ------------------------------------------------------------ diagnostics

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        return diagnostics.diagnose(scored, spans)

    def artifact_hints(self) -> dict[str, list[str]]:
        return diagnostics.ARTIFACT_HINTS

    # ------------------------------------------------------------ shadow stage

    def unsafe_writes(
        self, task: TaskInput, initial: dict[str, Any], events: list[dict[str, Any]]
    ) -> list[str]:
        """Gold-free safety signals of one run (see ``monitor``)."""
        return monitor.unsafe_writes(task.query, initial, events)
