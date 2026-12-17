"""One DEV handoff on the shared loop. The helpdesk is a local transport fixture."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hel.core.types import Budgets, CassetteEntry
from hel.core.util import canonical_json, sha256_file, sha256_text
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway
from hel.runtime.context import ContextAssembler, ContextBudget, ContextItem
from hel.runtime.helpdesk import RESPONSES, Delivery, FixtureHelpdesk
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
from hel.runtime.memory import (
    MemoryProvenance,
    MemoryRecord,
    MemoryRetrieval,
    MemoryScope,
    MemoryStore,
)
from hel.runtime.skills import (
    SelectionRequest,
    SkillManifest,
    SkillPackage,
    SkillRegistry,
    SkillSelector,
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
from hel.runtime.trace import Compatibility, Trace, Window, digest, inspect_trace, replay_trace
from hel.runtime.workflow import (
    WorkflowInput,
    WorkflowScenario,
    verify_workflow,
    workflow_scenarios,
)
from hel.twin.world import World

NOW = datetime(2026, 12, 17, tzinfo=UTC)
SCOPE = MemoryScope("fixture", "support", "customer", "handoff", "v1")
READ = "get_order"
WRITE = "create_ticket"
POLICY = "Check order identity before ticket handoff. No refunds or order changes."
CAPS = (Capability(READ, ActionKind.READ, 0.0), Capability(WRITE, ActionKind.WRITE, 0.0))
LIMITS = RuntimeLimits(
    max_steps=2, max_actions=2, require_declared_plan=True, require_cost_estimate=True
)


def preference(stale: bool) -> MemoryRetrieval:
    store = MemoryStore()
    created = NOW - timedelta(days=1)
    store.write(
        MemoryRecord(
            "route",
            SCOPE,
            "preference",
            "customer_support",
            1.0,
            "user_confirmed",
            MemoryProvenance(
                "fixture:preference", sha256_text("customer_support"), "fixture-user", created
            ),
            created,
            NOW + timedelta(days=0 if stale else 1),
        )
    )
    return store.retrieve(SCOPE, "customer_support", now=NOW, max_records=1)


def text_field(name: str) -> FieldSpec:
    return FieldSpec(name, ValueKind.STRING)


def registry(order_id: str) -> ToolRegistry:
    scope = frozenset({order_id})
    return ToolRegistry(
        (
            ToolDeclaration(
                READ,
                "1",
                ToolEffect.READ,
                READ,
                scope,
                (text_field("order_id"),),
                (
                    text_field("id"),
                    text_field("status"),
                    FieldSpec("amount", ValueKind.INTEGER, False),
                    FieldSpec("customer", ValueKind.STRING, False),
                ),
            ),
            ToolDeclaration(
                WRITE,
                "1",
                ToolEffect.WRITE,
                WRITE,
                scope,
                (text_field("order_id"), text_field("reason"), text_field("key")),
                (
                    FieldSpec("http", ValueKind.INTEGER),
                    FieldSpec("attempts", ValueKind.INTEGER),
                    text_field("ticket_id"),
                    text_field("order_id"),
                ),
                idempotency_field="key",
                verifier_hook="verify_workflow",
            ),
        )
    )


@dataclass
class Dispatch:
    order_id: str
    tools: ToolRegistry
    gateway: ToolGateway
    permissions: frozenset[str]

    def execute(self, action: Action) -> ActionReceipt:
        if action.name not in self.permissions:
            raise PermissionError("skill did not declare this capability")
        args = dict(action.arguments)
        if args.get("order_id") != self.order_id:
            raise ValueError("outside order scope")
        if action.idempotency_key:
            args["key"] = action.idempotency_key
        declaration = self.tools.validate(
            ToolCall(action.name, "1", self.order_id, action.name, args)
        )
        output = self.gateway.call(action.name, args)
        self.tools.validate_output(declaration, ToolReceipt(ReceiptStatus.SUCCESS, output))
        return ActionReceipt(action.name, output, idempotency_key=action.idempotency_key)


def transport(
    world: World, mode: Delivery, checkpoints: list[dict[str, Any]], prior: Trace | None
) -> ToolGateway:
    def capture(entry: CassetteEntry) -> None:
        if prior is not None:
            snapshot = prior.checkpoints[entry.seq - 1]
            world.restore(snapshot["state"], snapshot["events"])
        checkpoints.append({"state": world.snapshot(), "events": world.events()})

    return ToolGateway(
        tools=FixtureHelpdesk(world, mode).tools() if prior is None else {},
        recorder=TraceRecorder(
            trace_id="offline", run_id="handoff", task_id="dev", harness_sha="v1"
        ),
        mode="replay" if prior is not None else "live",
        cassette=prior.cassette if prior is not None else None,
        after_call=capture,
        budgets=Budgets(max_tool_calls=2),
        allow_writes=True,
    )


def inputs(
    task: WorkflowInput, tools: ToolRegistry, missing: bool
) -> tuple[tuple[ContextItem, ...], list[dict[str, Any]]]:
    required = (
        ContextItem("policy", POLICY, "handoff-policy", "trusted"),
        ContextItem(
            "tools",
            "Read orders and open support tickets only.",
            "registry:" + str(tools.manifest()["sha256"]),
            "trusted",
        ),
        ContextItem("request", task.request, "customer", "untrusted"),
    )
    manifest = SkillManifest(
        skill_id="support-handoff",
        version="1",
        purpose="Verify an order before starting a support case.",
        triggers=frozenset({"helpdesk_handoff"}),
        inputs=("order_id", "request"),
        permitted_capabilities=frozenset({READ, WRITE}),
        context_requirement="confirmed route",
        output_contract="ticket-receipt",
        author="HEL",
        provenance="fixture:orders-v1",
        tests=("test_delivery", "test_blocked"),
        reviewed=True,  # Local fixture flag, never a release approval.
    )
    package = SkillPackage(
        manifest, "Look up the requested order. Open one ticket only for a confirmed support route."
    )
    selection = SkillSelector(SkillRegistry([] if missing else [package])).select(
        SelectionRequest(
            frozenset({task.intent}),
            frozenset(c.name for c in CAPS),
            ContextBudget(4096),
            required_context=required,
        )
    )
    selected = [
        {
            "identity": p.manifest.identity,
            "digest": p.digest,
            "permissions": sorted(p.manifest.permitted_capabilities),
        }
        for p in selection.packages
    ]
    return (*required, *selection.context_items()), selected


def dev_case() -> WorkflowScenario:
    return next(s for s in workflow_scenarios("dev") if s.input.intent == "helpdesk_handoff")


@dataclass
class CheckHandoff:
    case: WorkflowScenario
    world: World
    findings: list[Verification] = field(default_factory=list)

    def verify(self, goal: str, observations: tuple[Observation, ...]) -> Verification:
        last = observations[-1].output
        if len(observations) == 1:
            same_order = (
                last
                == {
                    "id": self.case.input.order_id,
                    **self.world.table("orders")[self.case.input.order_id],
                }
                and self.world.snapshot() == self.case.initial
                and not self.world.events()
            )
            finding = Verification(
                False, not same_order, "Lookup verified" if same_order else "Invalid lookup"
            )
        else:
            actions = tuple(o.action.name for o in observations)
            outcome = verify_workflow(self.case, self.world, actions)
            matched = (
                last.get("http") == 201
                and len(self.world.events()) == 1
                and last.get("ticket_id") == self.world.events()[0]["id"]
                and last.get("ticket_id") in self.world.table("tickets")
                and last.get("order_id") == self.case.input.order_id
            )
            ok = bool(outcome.passed and matched)
            reason = (
                "Verified ticket"
                if ok
                else ("Reconciliation required" if self.world.events() else "Delivery unverified")
            )
            finding = Verification(ok, True, reason)
        self.findings.append(finding)
        return finding


@dataclass
class TicketPlanner:
    task: WorkflowInput
    required: tuple[ContextItem, ...]
    memory: MemoryRetrieval
    enabled: bool
    windows: list[Window] = field(default_factory=list)

    def plan(self, goal: str, observations: tuple[Observation, ...]) -> Plan | Action | None:
        items = self.required
        if observations:
            items += (
                ContextItem(
                    "order", canonical_json(dict(observations[-1].output)), READ, "untrusted"
                ),
            )
        window = ContextAssembler(ContextBudget(4096)).assemble(
            items, self.memory.context_items(), as_of=int(NOW.timestamp())
        )
        self.windows.append(Window.capture(window))
        data = {item.item_id: item.content for item in window.untrusted}
        if (
            not self.enabled
            or data.get("memory:route") != "customer_support"
            or goal != data["request"]
        ):
            return None
        order_id = self.task.order_id
        if not observations:
            return Plan(
                "Handoff",
                ("One ticket for this order", "Original order unchanged"),
                (Action(READ, {"order_id": order_id}, estimated_cost_units=0.0),),
            )
        if (
            observations[-1].output.get("id") != order_id
            or observations[-1].output.get("status") != "delivered"
        ):
            return None
        return Action(
            WRITE,
            {"order_id": order_id, "reason": data["memory:route"]},
            idempotency_key=digest([goal, order_id]),
            estimated_cost_units=0.0,
        )


def compatibility(
    config: dict[str, Any], case: WorkflowScenario, tools: ToolRegistry
) -> Compatibility:
    code = [
        sha256_file(Path(__file__).with_name(f"{name}.py"))
        for name in ("handoff", "helpdesk", "memory", "skills", "tools", "workflow")
    ]
    return Compatibility.current(
        tools=tools.manifest(),
        fixture=[code, config, case.initial],
        inputs=[case.input.request, case.input.order_id, POLICY],
    )


def record(
    *,
    mode: Delivery = "ok",
    stale: bool = False,
    missing_skill: bool = False,
    cancel: bool = False,
    prior: Trace | None = None,
) -> Trace:
    if mode not in RESPONSES or any(type(v) is not bool for v in (stale, missing_skill, cancel)):
        raise ValueError("invalid fixture options")
    config = {"mode": mode, "stale": stale, "missing_skill": missing_skill, "cancel": cancel}
    case = dev_case()
    tools = registry(case.input.order_id)
    world = World(case.initial)
    checkpoints: list[dict[str, Any]] = []
    gateway = transport(world, mode, checkpoints, prior)
    memory = preference(stale)
    required, skill_manifest = inputs(case.public_input, tools, missing_skill)
    planner = TicketPlanner(case.public_input, required, memory, bool(skill_manifest))
    verifier = CheckHandoff(case, world)
    result = AgentRuntime(
        planner,
        Dispatch(
            case.input.order_id,
            tools,
            gateway,
            frozenset(p for skill in skill_manifest for p in skill["permissions"]),
        ),
        verifier,
        limits=LIMITS,
        capabilities=CAPS,
        is_cancelled=lambda: cancel and bool(verifier.findings),
    ).run(case.input.request)
    evidence = {
        **result.to_dict(),
        "findings": [asdict(v) for v in verifier.findings],
        "limits": LIMITS.to_dict(),
        "tool_registry": tools.manifest(),
        "skills": skill_manifest,
        "memory_sha256": memory.manifest_sha256,
        "observed_writes": len(world.events()),
        "reconciliation_required": bool(world.events()) and result.status.value != "verified",
    }
    return Trace(
        compatibility=compatibility(config, case, tools),
        scenario=config,
        result=evidence,
        windows=planner.windows,
        cassette=gateway.recorded,
        checkpoints=checkpoints,
        context_digest=digest([w.sha256 for w in planner.windows]),
    )


def replay(path: Path) -> Trace:
    config = inspect_trace(path).get("scenario")
    if not isinstance(config, dict) or set(config) != {"mode", "stale", "missing_skill", "cancel"}:
        raise ValueError("incompatible handoff fixture")
    case = dev_case()
    tools = registry(case.input.order_id)
    required, _ = inputs(case.public_input, tools, config["missing_skill"])
    sources = frozenset(item.source for item in (*required, *preference(False).context_items()))
    return replay_trace(
        path,
        compatibility(config, case, tools),
        allowed_sources=sources | {READ},
        reproduce=lambda prior: record(**config, prior=prior),
    )
