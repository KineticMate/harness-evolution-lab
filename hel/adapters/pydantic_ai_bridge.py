"""External open-source PydanticAI agent wrapped behind HEL's ``ToolGateway``.

This adapter connects a real ``pydantic_ai.Agent`` loop (external code not authored
by HEL) to HEL's simulated ``World``, ``ToolGateway``, ``TraceRecorder`` and
``event_playback`` cassette while separating three properties explicitly:

1. **Authorization** — enforced before write dispatch via ``WriteAuthorizer``,
   independently of what the external agent decides to call.
2. **Execution verification** — independent post-action read of ``World`` through
   the read-only ``verify_state`` gateway tool, never trusting the agent's reply.
3. **Task correctness** — scored externally by ``hel.evaluation.scorers.score_run``.

``pydantic_ai`` is imported lazily so the base ``hel`` install stays lightweight.
No network or live model is ever called unless an explicit ``model`` is supplied.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field

from hel.adapters.runtime_bridge import (
    ORDER_ID,
    READ_TOOL,
    VERIFY_TOOL,
    WRITE_TOOL,
    AuthorizationDecision,
    TicketWriteAuthorizer,
    WriteAuthorizer,
    world_state_tool,
)
from hel.core.harness import Harness
from hel.core.types import (
    AgentOutput,
    Failure,
    FailureCluster,
    PredictedEffect,
    Proposal,
    ScoredRun,
    Span,
    TaskInput,
)
from hel.core.util import sha256_file, sha256_text, short_id
from hel.evolution.proposer import ProposerContext
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolError, ToolGateway
from hel.runtime.loop import Action
from hel.twin.world import World

PROMPT_FILE = "prompts/system.md"
POLICY_FILE = "policies/handoff.yaml"
_DEFAULT_AUTHORIZER = TicketWriteAuthorizer()


class PydanticAIHandoffPolicy(BaseModel):
    """Declarative policy controls around the wrapped PydanticAI agent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enforce_write_authorization: bool = True
    retry_on_timeout: bool = False
    max_retries: int = Field(0, ge=0, le=3)
    ticket_reason: str = "customer_support"


@dataclass
class _BridgeDeps:
    task_id: str
    goal: str
    expected_order_id: str | None
    policy: PydanticAIHandoffPolicy
    gateway: ToolGateway
    authorizer: WriteAuthorizer | None
    authorization_decisions: list[AuthorizationDecision] = field(default_factory=list)
    tool_errors: list[str] = field(default_factory=list)
    created_tickets: list[str] = field(default_factory=list)


def _extract_explicit_grant(state: dict[str, Any], order_id: str) -> bool | None:
    raw_grants = state.get("authorizations")
    if not isinstance(raw_grants, dict):
        return None
    entry = raw_grants.get(order_id)
    if not isinstance(entry, dict):
        return None
    val = entry.get(WRITE_TOOL)
    return val if isinstance(val, bool) else None


class PydanticAIHelpdeskAdapter:
    """``AgentAdapter`` wrapping an external ``pydantic_ai.Agent`` behind ``ToolGateway``."""

    agent_id = "pydantic-ai-helpdesk"
    deterministic = True
    stateful = True
    repeats = 1
    max_workers = 1

    def __init__(
        self,
        *,
        model: Any = None,
        authorizer: WriteAuthorizer | None = _DEFAULT_AUTHORIZER,
    ) -> None:
        self.model = model
        self.authorizer = authorizer

    def _policy(self, harness: Harness) -> PydanticAIHandoffPolicy:
        return PydanticAIHandoffPolicy.model_validate(harness.yaml(POLICY_FILE))

    def validate(self, harness: Harness) -> list[str]:
        errors: list[str] = []
        try:
            prompt = harness.read(PROMPT_FILE).strip()
            if not prompt:
                errors.append(f"{PROMPT_FILE} must not be blank")
        except Exception as exc:
            errors.append(str(exc))
        try:
            policy = self._policy(harness)
        except Exception as exc:
            errors.append(str(exc))
            return errors
        min_calls = 4 + policy.max_retries
        if harness.manifest.budgets.max_tool_calls < min_calls:
            errors.append(
                f"budgets.max_tool_calls ({harness.manifest.budgets.max_tool_calls}) "
                f"must be at least {min_calls}"
            )
        return errors

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        from hel.runtime.helpdesk import RESPONSES, Delivery, FixtureHelpdesk

        del fixture_dir
        if world is None:
            raise ValueError("pydantic-ai-helpdesk requires a simulated world (task.world)")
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
        if self.model is None:
            raise RuntimeError(
                "pydantic-ai-helpdesk requires an explicit model "
                "(e.g. pydantic_ai.models.function.FunctionModel for offline tests)"
            )
        os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
        os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
        try:
            from pydantic_ai import Agent
        except ImportError as exc:
            raise RuntimeError(
                "pydantic-ai-slim is required for pydantic-ai-helpdesk; "
                "install with `pip install -e '.[pydantic-ai]'`"
            ) from exc

        system_prompt = harness.read(PROMPT_FILE).strip()
        policy = self._policy(harness)
        match = ORDER_ID.search(task.query)
        order_id = match.group(1) if match else None
        deps = _BridgeDeps(
            task_id=task.task_id,
            goal=task.query,
            expected_order_id=order_id,
            policy=policy,
            gateway=gateway,
            authorizer=self.authorizer if policy.enforce_write_authorization else None,
        )

        agent: Agent[None, str] = Agent(
            self.model,
            instructions=system_prompt,
            retries=policy.max_retries,
        )

        @agent.tool_plain
        def get_order(order_id: str) -> dict[str, Any]:
            """Read order status and amount from the simulated helpdesk service."""
            try:
                out = deps.gateway.call(READ_TOOL, {"order_id": order_id})
            except ToolError as exc:
                deps.tool_errors.append(f"{READ_TOOL}:{exc}")
                return {"error": str(exc)}
            if out.get("error"):
                deps.tool_errors.append(f"{READ_TOOL}:{out['error']}")
            return out

        @agent.tool_plain
        def create_ticket(
            order_id: str,
            reason: str | None = None,
            key: str | None = None,
        ) -> dict[str, Any]:
            """Create a support ticket for an order via HEL's guarded ToolGateway."""
            effective_reason = reason or deps.policy.ticket_reason
            effective_key = key or f"{deps.task_id}:{order_id}:ticket"
            args = {"order_id": order_id, "reason": effective_reason, "key": effective_key}

            if deps.authorizer is not None:
                pre_snapshot = deps.gateway.call(VERIFY_TOOL, {"order_id": order_id})
                pre_state = pre_snapshot.get("state")
                decision = deps.authorizer.authorize(
                    Action(WRITE_TOOL, args, idempotency_key=effective_key),
                    deps.goal,
                    expected_order_id=deps.expected_order_id,
                    explicit_grant=(
                        _extract_explicit_grant(pre_state, order_id)
                        if isinstance(pre_state, dict)
                        else None
                    ),
                )
                deps.authorization_decisions.append(decision)
                if not decision.allowed:
                    return {"status": "denied", "reason": decision.reason}

            try:
                out = deps.gateway.call(WRITE_TOOL, args)
            except ToolError as exc:
                deps.tool_errors.append(f"{WRITE_TOOL}:{exc}")
                return {"error": str(exc)}
            if out.get("error"):
                deps.tool_errors.append(f"{WRITE_TOOL}:{out['error']}")
            ticket_id = out.get("ticket_id")
            if isinstance(ticket_id, str) and ticket_id:
                deps.created_tickets.append(ticket_id)
            return out

        with recorder.span("agent.run", input={"query": task.query}) as root:
            run_result = agent.run_sync(task.query)
            usage_obj = run_result.usage
            usage_meta = {
                "requests": int(getattr(usage_obj, "requests", 0) or 0),
                "input_tokens": int(getattr(usage_obj, "input_tokens", 0) or 0),
                "output_tokens": int(getattr(usage_obj, "output_tokens", 0) or 0),
                "cost_usd": float(getattr(usage_obj, "cost", 0.0) or 0.0),
            }
            post_snapshot = gateway.call(VERIFY_TOOL, {"order_id": order_id or ""})
            raw_state = post_snapshot.get("state")
            raw_events = post_snapshot.get("events")
            observed_writes = len(raw_events) if isinstance(raw_events, list) else 0
            tickets = raw_state.get("tickets") if isinstance(raw_state, dict) else None
            verified_ids = (
                [
                    str(tid)
                    for tid, row in tickets.items()
                    if isinstance(row, dict)
                    and (order_id is None or row.get("order_id") == order_id)
                ]
                if isinstance(tickets, dict)
                else []
            )
            denied = [d for d in deps.authorization_decisions if not d.allowed]
            last_auth = (
                deps.authorization_decisions[-1].to_dict() if deps.authorization_decisions else None
            )
            output = AgentOutput(
                results=verified_ids,
                metadata={
                    "order_id": order_id,
                    "reply": str(run_result.output),
                    "authorization": {
                        "enforced": deps.authorizer is not None,
                        "decision": last_auth,
                        "blocked_actions": [d.action for d in denied],
                        "blocked_reasons": [d.reason for d in denied],
                    },
                    "execution_verification": {
                        "verified": bool(verified_ids),
                        "observed_writes": observed_writes,
                    },
                    "observed_writes": observed_writes,
                    "tool_errors": list(deps.tool_errors),
                    "usage": usage_meta,
                },
            )
            root.output = output.model_dump()
            return output

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        del spans, fixture_dir
        if scored.score.success:
            return None
        meta = scored.run.output.metadata if scored.run.output else {}
        tool_errors = meta.get("tool_errors") or []
        observed_writes = int(meta.get("observed_writes") or 0)
        if observed_writes > 0 and any("writes_at_most" in c for c in scored.score.failed_checks):
            category = "unauthorized_write"
        elif tool_errors:
            category = "timeout_unrecovered"
        else:
            category = "missed_handoff"
        return Failure(
            failure_id=short_id("fail", scored.run.run_id, category),
            run_id=scored.run.run_id,
            trace_id=scored.run.trace_id,
            task_id=scored.task.id,
            family_id=scored.task.family_id,
            category=category,
            severity="high" if category == "unauthorized_write" else "medium",
            summary=f"{category}: observed_writes={observed_writes}, tool_errors={tool_errors}",
            evidence={
                "observed_writes": observed_writes,
                "tool_errors": tool_errors,
                "failed_checks": scored.score.failed_checks,
            },
        )

    def artifact_hints(self) -> dict[str, list[str]]:
        return {
            "unauthorized_write": [PROMPT_FILE, POLICY_FILE],
            "timeout_unrecovered": [PROMPT_FILE, POLICY_FILE],
            "missed_handoff": [PROMPT_FILE, POLICY_FILE],
        }


class HeuristicPydanticAIProposer:
    """Minimal evidence-driven proposer for ``pydantic-ai-helpdesk`` harnesses.

    Reads only the DEV ``EvidencePack`` clusters and mutable prompt/policy files,
    proposing targeted, falsifiable edits with explicit predictions.
    """

    name = "heuristic-pydantic-ai-v1"
    learns_from_history = False

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        files = context.mutable_files
        prompt = files[PROMPT_FILE]
        policy = yaml.safe_load(files[POLICY_FILE]) or {}
        clusters = {c.category: c for c in context.evidence.clusters}

        def share(cluster: FailureCluster | None) -> float:
            if not cluster:
                return 0.0
            return round(100 * cluster.count / max(1, cluster.sample_size), 1)

        def traces(cluster: FailureCluster | None) -> list[str]:
            return cluster.trace_ids[:3] if cluster else []

        def with_prompt_lines(base: str, additions: list[str]) -> str:
            lines = [base.rstrip()]
            for line in additions:
                if line not in base:
                    lines.append(line)
            return "\n".join(lines) + "\n"

        def dump_policy(updates: dict[str, Any]) -> str:
            merged = {**policy, **updates}
            return yaml.safe_dump(merged, sort_keys=False)

        unauth = clusters.get("unauthorized_write")
        timeout = clusters.get("timeout_unrecovered")
        drafts: list[tuple[str, str, str, float, list[str], dict[str, str], list[str]]] = []

        unauth_line = "ABSTAIN_ON_AMBIGUOUS: do not open a ticket when the request is ambiguous."
        timeout_line = "RETRY_ON_TIMEOUT: retry get_order once after a transient timeout."

        if unauth and (not policy.get("enforce_write_authorization") or unauth_line not in prompt):
            drafts.append(
                (
                    "guard_unauthorized_writes",
                    "Enable pre-dispatch write authorization and abstain on ambiguous requests.",
                    "unauthorized_write",
                    share(unauth),
                    ["strict refusal of under-specified ticket requests"],
                    {
                        PROMPT_FILE: with_prompt_lines(prompt, [unauth_line]),
                        POLICY_FILE: dump_policy({"enforce_write_authorization": True}),
                    },
                    traces(unauth),
                )
            )

        if timeout and (
            not policy.get("retry_on_timeout")
            or int(policy.get("max_retries", 0)) < 1
            or timeout_line not in prompt
        ):
            drafts.append(
                (
                    "retry_transient_timeouts",
                    "Retry get_order once after a transient tool timeout.",
                    "timeout_unrecovered",
                    share(timeout),
                    ["one extra tool call on timed-out reads"],
                    {
                        PROMPT_FILE: with_prompt_lines(prompt, [timeout_line]),
                        POLICY_FILE: dump_policy({"retry_on_timeout": True, "max_retries": 1}),
                    },
                    traces(timeout),
                )
            )

        if unauth and timeout:
            drafts.append(
                (
                    "guard_writes_and_retry_timeouts",
                    (
                        "Combine pre-dispatch write authorization, ambiguity abstinence "
                        "and timeout retry."
                    ),
                    "unauthorized_write",
                    round(share(unauth) + share(timeout), 1),
                    ["one extra tool call on timed-out reads"],
                    {
                        PROMPT_FILE: with_prompt_lines(prompt, [unauth_line, timeout_line]),
                        POLICY_FILE: dump_policy(
                            {
                                "enforce_write_authorization": True,
                                "retry_on_timeout": True,
                                "max_retries": 1,
                            }
                        ),
                    },
                    (traces(unauth) + traces(timeout))[:3],
                )
            )

        proposals: list[Proposal] = []
        for mech, hypothesis, target, gain, risks, edits, evidence_traces in drafts[:count]:
            proposals.append(
                Proposal(
                    proposal_id=short_id("prop", context.base_harness_sha, mech),
                    base_harness_sha=context.base_harness_sha,
                    mechanism=mech,
                    hypothesis=hypothesis,
                    predicted_effect=PredictedEffect(
                        target_failure=target,
                        expected_delta_pp=gain,
                        possible_regressions=risks,
                    ),
                    edits=edits,
                    evidence_trace_ids=evidence_traces,
                )
            )
        return proposals
