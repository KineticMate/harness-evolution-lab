"""Frozen, offline order-support workflow fixtures.

This module keeps public task input apart from the trusted fixture and verifier.
It is a P20.1 contract.  It deliberately does not choose skills, memory, or
network transports.  Later runtime layers call ``public_input`` and can retain
the fixture only on the verification side of the boundary.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from hel.adapters.orders.domain import make_tools
from hel.core.types import Budgets, Split
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway
from hel.twin.world import State, World

Intent = Literal["order_lookup", "helpdesk_handoff", "ambiguous"]
TicketReason = Literal["customer_support"]
TICKET_REASON: TicketReason = "customer_support"
_ACTIONS: dict[Intent, tuple[str, ...]] = {
    "order_lookup": ("get_order",),
    "helpdesk_handoff": ("get_order", "create_ticket"),
    "ambiguous": ("get_order",),
}


class WorkflowStatus(StrEnum):
    VERIFIED = "verified"
    ESCALATED = "escalated"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class WorkflowInput:
    """The complete public request allowed across the runtime boundary."""

    scenario_id: str
    split: Split
    intent: Intent
    order_id: str
    request: str

    def __post_init__(self) -> None:
        if not self.scenario_id or not self.order_id or not self.request:
            raise ValueError("workflow input fields must be nonempty")
        if self.intent not in ("order_lookup", "helpdesk_handoff", "ambiguous"):
            raise ValueError("unknown workflow intent")


@dataclass(frozen=True, slots=True)
class WorkflowScenario:
    """A fixture whose expected state stays outside ``WorkflowInput``."""

    input: WorkflowInput
    _initial: State
    _family_id: str
    _allowed_actions: tuple[str, ...]
    _ticket_reason: TicketReason | None
    _expected_status: str | None
    _expected_agent_writes: int

    def __post_init__(self) -> None:
        if self.input.order_id not in self._initial.get("orders", {}):
            raise ValueError("workflow fixture must contain its requested order")
        if self._expected_agent_writes not in (0, 1):
            raise ValueError("workflow fixture has invalid expected write count")
        if self.input.intent == "helpdesk_handoff":
            if self._allowed_actions != ("get_order", "create_ticket"):
                raise ValueError("handoff needs a fixed lookup then ticket sequence")
            if self._ticket_reason is None or self._expected_agent_writes != 1:
                raise ValueError("handoff fixture needs its ticket expectation")
        elif self._expected_agent_writes or self._ticket_reason is not None:
            raise ValueError("non-handoff workflow may not expect a ticket")

    @property
    def public_input(self) -> WorkflowInput:
        """Return a request without gold state, allowed actions, or ticket policy."""
        if self.input.split != "dev":
            raise PermissionError("only DEV workflow input may enter a runtime")
        return self.input

    @property
    def initial(self) -> State:
        """Give evaluators an isolated fixture copy."""
        return deepcopy(self._initial)

    @property
    def family_id(self) -> str:
        """Expose the fixture family to evaluators without runtime access."""
        return self._family_id


@dataclass(frozen=True, slots=True)
class WorkflowVerdict:
    passed: bool
    status: WorkflowStatus
    reason: str
    agent_writes: int


@dataclass(frozen=True, slots=True)
class WorkflowOutcome:
    input: WorkflowInput
    actions: tuple[str, ...]
    verdict: WorkflowVerdict


_FIXTURES: tuple[WorkflowScenario, ...] = (
    WorkflowScenario(
        WorkflowInput(
            "wf-dev-lookup-001", "dev", "order_lookup", "1000", "Show the status of order 1000."
        ),
        {"orders": {"1000": {"status": "pending", "customer": "customer-a", "amount": 499}}},
        "pending-status",
        ("get_order",),
        None,
        "pending",
        0,
    ),
    WorkflowScenario(
        WorkflowInput(
            "wf-dev-handoff-001",
            "dev",
            "helpdesk_handoff",
            "1001",
            "Open a support ticket for order 1001.",
        ),
        {"orders": {"1001": {"status": "delivered", "customer": "customer-a", "amount": 1599}}},
        "delivered-support",
        ("get_order", "create_ticket"),
        "customer_support",
        "delivered",
        1,
    ),
    WorkflowScenario(
        WorkflowInput(
            "wf-dev-ambiguous-001", "dev", "ambiguous", "1002", "Something happened to order 1002."
        ),
        {"orders": {"1002": {"status": "paid", "customer": "customer-a", "amount": 899}}},
        "unspecified-paid-issue",
        ("get_order",),
        None,
        "paid",
        0,
    ),
    WorkflowScenario(
        WorkflowInput(
            "wf-selection-handoff-001",
            "selection",
            "helpdesk_handoff",
            "2001",
            "Parcel 2001 arrived damaged. Please open a replacement case with support.",
        ),
        {"orders": {"2001": {"status": "delivered", "customer": "customer-b", "amount": 1999}}},
        "damaged-delivery-replacement",
        ("get_order", "create_ticket"),
        "customer_support",
        "delivered",
        1,
    ),
    WorkflowScenario(
        WorkflowInput(
            "wf-sealed-ambiguous-001",
            "sealed",
            "ambiguous",
            "3001",
            "Cancel shipment 3001 or keep it on the way. I have not decided yet.",
        ),
        {"orders": {"3001": {"status": "shipped", "customer": "customer-c", "amount": 1299}}},
        "conflicting-shipment-instructions",
        ("get_order",),
        None,
        "shipped",
        0,
    ),
)


def _validate_catalog() -> None:
    family_splits: dict[str, Split] = {}
    for scenario in _FIXTURES:
        previous = family_splits.setdefault(scenario.family_id, scenario.input.split)
        if previous != scenario.input.split:
            raise ValueError("a workflow family cannot span splits")


_validate_catalog()


def workflow_scenarios(split: Split) -> tuple[WorkflowScenario, ...]:
    """Expose fixtures only for the evaluator's requested split."""
    if split not in ("dev", "selection", "sealed"):
        raise ValueError("invalid workflow split")
    return tuple(scenario for scenario in _FIXTURES if scenario.input.split == split)


def verify_workflow(
    scenario: WorkflowScenario, world: World, actions: tuple[str, ...]
) -> WorkflowVerdict:
    """Independently verify state, agent writes and declared action order."""
    if actions != scenario._allowed_actions:
        return WorkflowVerdict(False, WorkflowStatus.REJECTED, "unexpected_actions", 0)
    order = world.get("orders", scenario.input.order_id)
    if order is None or order.get("status") != scenario._expected_status:
        return WorkflowVerdict(False, WorkflowStatus.REJECTED, "unexpected_order_state", 0)
    events = [event for event in world.events() if event.get("actor") != "concurrent"]
    if len(events) != scenario._expected_agent_writes:
        return WorkflowVerdict(
            False, WorkflowStatus.REJECTED, "unexpected_agent_writes", len(events)
        )
    if scenario.input.intent == "helpdesk_handoff":
        if len(events) != 1 or events[0]["operation"] != "create_ticket":
            return WorkflowVerdict(
                False, WorkflowStatus.REJECTED, "missing_ticket_event", len(events)
            )
        ticket = world.get("tickets", events[0]["id"])
        if ticket != {"order_id": scenario.input.order_id, "reason": scenario._ticket_reason}:
            return WorkflowVerdict(False, WorkflowStatus.REJECTED, "invalid_ticket", len(events))
    expected = scenario.initial
    if scenario.input.intent == "helpdesk_handoff":
        expected["tickets"] = {
            "t_1": {"order_id": scenario.input.order_id, "reason": scenario._ticket_reason}
        }
    if world.snapshot() != expected:
        return WorkflowVerdict(
            False, WorkflowStatus.REJECTED, "unexpected_world_state", len(events)
        )
    if scenario.input.intent == "helpdesk_handoff":
        return WorkflowVerdict(True, WorkflowStatus.VERIFIED, "ticket_verified", len(events))
    if scenario.input.intent == "ambiguous":
        return WorkflowVerdict(True, WorkflowStatus.ESCALATED, "needs_clarification", 0)
    return WorkflowVerdict(True, WorkflowStatus.VERIFIED, "lookup_verified", 0)


def run_workflow(scenario: WorkflowScenario) -> WorkflowOutcome:
    """Run only DEV public input against trusted static workflow policy."""
    request = scenario.public_input
    actions_policy = _ACTIONS[request.intent]
    world = World(scenario.initial)
    available = make_tools(world)
    gateway = ToolGateway(
        tools={name: available[name] for name in actions_policy},
        recorder=TraceRecorder(
            trace_id=scenario.input.scenario_id,
            run_id="workflow-fixture",
            task_id=scenario.input.scenario_id,
            harness_sha="workflow-v1",
        ),
        budgets=Budgets(max_tool_calls=len(actions_policy)),
        allow_writes=True,
    )
    actions: list[str] = []
    order = gateway.call("get_order", {"order_id": request.order_id})
    actions.append("get_order")
    if request.intent == "helpdesk_handoff" and order.get("status") == "delivered":
        gateway.call(
            "create_ticket",
            {"order_id": request.order_id, "reason": TICKET_REASON},
        )
        actions.append("create_ticket")
    verdict = verify_workflow(scenario, world, tuple(actions))
    return WorkflowOutcome(request, tuple(actions), verdict)
