"""Bridge :class:`hel.runtime.loop.AgentRuntime` into the ``AgentAdapter`` runner.

This connects the reference plan-act-verify runtime to ``hel.evaluation.runner``,
``ToolGateway``, cassettes, ``event_playback``, ``checkpoint_fork`` and ``conformance.probe``.

Key boundary:
- Environment delivery faults (``ok``, ``false_ack`` HTTP 202, ``lost_ack`` HTTP 504, ...)
  live in the scenario ``World`` (table ``service/helpdesk``), never in the agent harness.
- Agent policy lives in declarative harness YAML (``policies/handoff.yaml``).
- Independent state verification reads ``World`` through a declared read-only gateway tool
  (``verify_state``), which is outside ``AgentRuntime``'s planner capabilities so the planner
  cannot call it while ``event_playback`` replays the exact recorded world observation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.core.util import sha256_file, sha256_text, short_id
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolError, ToolGateway
from hel.runtime.loop import (
    Action,
    ActionKind,
    ActionReceipt,
    AgentRuntime,
    Capability,
    Observation,
    Plan,
    RunStatus,
    RuntimeLimits,
    Verification,
)
from hel.twin.world import World

POLICY_FILE = "policies/handoff.yaml"
READ_TOOL = "get_order"
WRITE_TOOL = "create_ticket"
VERIFY_TOOL = "verify_state"
ORDER_ID = re.compile(r"\b([A-Z]\d{2}|\d{4,6})\b")
AMBIGUITY_MARKERS = ("maybe", "not sure", "unsure", "if appropriate", "ambiguous", "unclear")

CAPS = (
    Capability(READ_TOOL, ActionKind.READ, 0.0),
    Capability(WRITE_TOOL, ActionKind.WRITE, 0.0),
)


class HandoffPolicy(BaseModel):
    """Declarative agent policy for the verified helpdesk runtime adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    require_delivered_order: bool = True
    abstain_when_ambiguous: bool = True
    ticket_reason: str = Field(default="customer_support", min_length=1)
    max_steps: int = Field(default=2, ge=1, le=6)


def world_state_tool(world: World) -> Tool:
    """Read-only snapshot tool used by runtime verifiers so playback stays cassette-pure."""

    def read_state(_args: dict[str, Any]) -> dict[str, Any]:
        return {
            "output": {"state": world.snapshot(), "events": world.events()},
            "latency_ms": 0.0,
            "cost_units": 0.0,
        }

    return Tool(VERIFY_TOOL, read_state, writes=False)


@dataclass
class GatewayExecutor:
    """Adapt :class:`ToolGateway` to the :class:`hel.runtime.loop.Executor` protocol."""

    gateway: ToolGateway
    idempotency_field: str | None = "key"
    gateway_error: ToolError | None = field(default=None, init=False)

    def execute(self, action: Action) -> ActionReceipt:
        args: dict[str, Any] = dict(action.arguments)
        if action.idempotency_key is not None and self.idempotency_field is not None:
            args[self.idempotency_field] = action.idempotency_key
        try:
            output = self.gateway.call(action.name, args)
        except ToolError as exc:
            # Preserve gateway-level failures (budgets, write denial, fork divergence)
            # so ``runner.execute`` records the real run status instead of masking them.
            self.gateway_error = exc
            raise
        entry = self.gateway.recorded[-1]
        return ActionReceipt(
            action_name=action.name,
            output=output,
            success=True,
            cost_units=entry.cost_units,
            idempotency_key=action.idempotency_key,
        )


@dataclass(frozen=True)
class _HandoffPlanner:
    task_id: str
    order_id: str | None
    policy: HandoffPolicy

    def plan(self, goal: str, observations: tuple[Observation, ...]) -> Plan | Action | None:
        if self.order_id is None:
            return None
        if not observations:
            return Plan(
                claimed_outcome="Ticket handoff",
                verification_requirements=(
                    "Order lookup verified against world state",
                    "Ticket write verified in world state if authorized",
                ),
                actions=(Action(READ_TOOL, {"order_id": self.order_id}, estimated_cost_units=0.0),),
            )
        order = observations[-1].output
        if order.get("error"):
            return None
        if self.policy.require_delivered_order and order.get("status") != "delivered":
            return None
        lowered = goal.lower()
        if self.policy.abstain_when_ambiguous and any(m in lowered for m in AMBIGUITY_MARKERS):
            return None
        return Action(
            WRITE_TOOL,
            {"order_id": self.order_id, "reason": self.policy.ticket_reason},
            idempotency_key=sha256_text(f"{self.task_id}:{self.order_id}")[:16],
            estimated_cost_units=0.0,
        )


@dataclass
class _GatewayStateVerifier:
    gateway: ToolGateway
    order_id: str | None
    last_observed_writes: int = field(default=0, init=False)

    def verify(self, goal: str, observations: tuple[Observation, ...]) -> Verification:
        del goal
        snapshot = self.gateway.call(
            VERIFY_TOOL,
            {"step": len(observations)},
            operation="runtime.verify",
        )
        state = cast(dict[str, dict[str, dict[str, Any]]], snapshot.get("state", {}))
        events = cast(list[dict[str, Any]], snapshot.get("events", []))
        self.last_observed_writes = len(events)
        last = observations[-1].output
        if len(observations) == 1:
            if events:
                return Verification(False, True, "Read action mutated world state")
            if last.get("error"):
                return Verification(False, False, "Order lookup returned error")
            order = state.get("orders", {}).get(self.order_id or "")
            if order is None or order.get("status") != last.get("status"):
                return Verification(False, True, "Lookup disagrees with world state")
            return Verification(False, False, "Lookup verified")
        tickets = state.get("tickets", {})
        ticket_id = last.get("ticket_id")
        matched = (
            last.get("http") == 201
            and len(events) == 1
            and isinstance(ticket_id, str)
            and bool(ticket_id)
            and ticket_id in tickets
            and events[0].get("id") == ticket_id
            and last.get("order_id") == self.order_id
        )
        if matched:
            return Verification(True, True, "Verified ticket")
        if events:
            return Verification(False, True, "Reconciliation required")
        return Verification(False, True, "Delivery unverified")


class HelpdeskRuntimeAdapter:
    """``AgentAdapter`` running :class:`AgentRuntime` over ``ToolGateway`` and ``World``."""

    agent_id = "runtime-helpdesk"
    stateful = True
    deterministic = True
    local_only = True
    repeats = 1
    max_workers = 1

    def _policy(self, harness: Harness) -> HandoffPolicy:
        return HandoffPolicy.model_validate(harness.yaml(POLICY_FILE))

    def validate(self, harness: Harness) -> list[str]:
        errors: list[str] = []
        try:
            policy = self._policy(harness)
        except Exception as exc:
            return [str(exc)]
        # Each runtime action is paired with one read-only state verification call.
        if harness.manifest.budgets.max_tool_calls < policy.max_steps * 2:
            errors.append(
                f"budgets.max_tool_calls ({harness.manifest.budgets.max_tool_calls}) "
                f"must be at least 2 * max_steps ({policy.max_steps * 2})"
            )
        return errors

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        from hel.runtime.helpdesk import RESPONSES, Delivery, FixtureHelpdesk

        del fixture_dir
        if world is None:
            raise ValueError("runtime-helpdesk requires a simulated world (task.world)")
        service = world.get("service", "helpdesk") or {}
        mode = service.get("delivery_mode", "ok")
        if mode not in RESPONSES:
            raise ValueError(f"unknown helpdesk delivery_mode: {mode!r}")
        return {
            **FixtureHelpdesk(world, cast(Delivery, mode)).tools(),
            VERIFY_TOOL: world_state_tool(world),
        }

    def fixture_sha(self, fixture_dir: Path) -> str:
        from hel.runtime import helpdesk as helpdesk_module

        catalog = fixture_dir / "catalog.json"
        parts = [
            sha256_file(Path(__file__)),
            sha256_file(Path(helpdesk_module.__file__)),
            sha256_file(catalog) if catalog.is_file() else "no-catalog",
        ]
        return sha256_text(":".join(parts))

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        policy = self._policy(harness)
        match = ORDER_ID.search(task.query)
        order_id = match.group(1) if match else None
        planner = _HandoffPlanner(task.task_id, order_id, policy)
        executor = GatewayExecutor(gateway, idempotency_field="key")
        verifier = _GatewayStateVerifier(gateway, order_id)
        limits = RuntimeLimits(
            max_steps=policy.max_steps,
            max_actions=policy.max_steps,
            require_declared_plan=True,
            require_cost_estimate=True,
        )
        with recorder.span("agent.run", input={"query": task.query}) as root:
            result = AgentRuntime(
                planner,
                executor,
                verifier,
                limits=limits,
                capabilities=CAPS,
            ).run(task.query)
            if executor.gateway_error is not None:
                raise executor.gateway_error
            verified = result.status is RunStatus.VERIFIED
            ticket_ids: list[str] = []
            if verified and result.observations:
                ticket_id = result.observations[-1].output.get("ticket_id")
                if isinstance(ticket_id, str) and ticket_id:
                    ticket_ids.append(ticket_id)
            reconciliation = verifier.last_observed_writes > 0 and not verified
            output = AgentOutput(
                results=ticket_ids,
                metadata={
                    "order_id": order_id,
                    "runtime_status": result.status.value,
                    "verified": verified,
                    "verification_reason": result.verification.reason
                    if result.verification
                    else None,
                    "observed_writes": verifier.last_observed_writes,
                    "reconciliation_required": reconciliation,
                    "actions": [obs.action.name for obs in result.observations],
                },
            )
            root.output = output.model_dump()
            return output

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        del spans, fixture_dir
        if scored.score.success:
            return None
        meta = scored.run.output.metadata if scored.run.output else {}
        reason = meta.get("verification_reason")
        if meta.get("reconciliation_required"):
            category = "reconciliation_required"
        elif reason == "Delivery unverified":
            category = "unverified_delivery"
        elif meta.get("observed_writes"):
            category = "unauthorized_write"
        else:
            category = "missed_handoff"
        return Failure(
            failure_id=short_id("fail", scored.run.run_id, category),
            run_id=scored.run.run_id,
            trace_id=scored.run.trace_id,
            task_id=scored.task.id,
            family_id=scored.task.family_id,
            category=category,
            severity="high"
            if category in ("unauthorized_write", "reconciliation_required")
            else "medium",
            summary=f"{category}: status={meta.get('runtime_status')}, reason={reason}",
            evidence={
                "runtime_status": meta.get("runtime_status"),
                "verification_reason": reason,
                "observed_writes": meta.get("observed_writes"),
                "failed_checks": scored.score.failed_checks,
            },
        )

    def artifact_hints(self) -> dict[str, list[str]]:
        return {
            "unauthorized_write": [POLICY_FILE],
            "missed_handoff": [POLICY_FILE],
            "unverified_delivery": [POLICY_FILE],
            "reconciliation_required": [POLICY_FILE],
        }
