"""Claude Agent SDK agent on the tau-bench retail domain (adapter ``tau-retail-sdk``).

The agent is the Claude Agent SDK (``claude-agent-sdk``, the agent loop of Claude Code)
with all built-in tools disabled. Its only tools are the 16 retail tools, served to it
by an in-process MCP server whose handlers call the ToolGateway, so every tool call is
traced, budgeted, recorded in the cassette and applied to the task's simulated world.

The harness is what a team would edit in a real Agent SDK deployment: the system
prompt (``prompts/system.md``), the domain policy (``prompts/policy.md``, the
tau-bench wiki at version 0.1.0) and one description per tool
(``prompts/tools.yaml``). The model and its turn limit (``policies/model.yaml``) are
frozen; the per-task USD cap is ``budgets.max_cost_units`` of the manifest.

What the Agent SDK does not allow, and what follows from it:

- Model requests and replies stay inside the Claude Code process, so they are not in
  the cassette. ``event_playback`` would have to call the model again, so this adapter
  refuses it. ``checkpoint_fork`` works: the recorded tool calls are served, and the
  model must make the same calls again before the fork point, or the fork fails as
  diverged.
- Cost is the SDK's own ``total_cost_usd``. When Claude Code runs on a subscription
  login it is an estimate of API cost, not a charge.

Authentication: with ``ANTHROPIC_API_KEY`` set, Claude Code uses that key; without it,
the login of the local Claude Code installation. The process loads no user, project or
local settings (no hooks, plugins, ``CLAUDE.md`` or other MCP servers), runs in an
empty temporary directory and keeps no session on disk.

``agent_fn`` is injectable; tests install a scripted agent and never start Claude Code.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field

from hel.adapters.tau_retail import diagnostics
from hel.adapters.tau_retail.domain import (
    TOOL_NAMES,
    WRITES,
    domain_sha,
    input_schemas,
    make_tools,
)
from hel.control.spend import SpendLimitReached, reserve_declared
from hel.core.adapter import ServiceFailure, is_rejected_request, service_call
from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.core.util import read_json, sha256_file, sha256_text
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import BudgetExceeded, Tool, ToolError, ToolGateway
from hel.twin.world import World

SYSTEM = "prompts/system.md"
POLICY = "prompts/policy.md"
TOOL_DESCRIPTIONS = "prompts/tools.yaml"
MODEL = "policies/model.yaml"
SERVER = "retail"


class ReplayUnsupported(RuntimeError):
    pass


class ModelPolicy(BaseModel):
    """Frozen solver settings (``policies/model.yaml``)."""

    model_config = ConfigDict(extra="forbid")

    model: str
    max_turns: int = Field(30, ge=1, le=100)
    effort: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class AgentRequest:
    system_prompt: str
    prompt: str
    tools: list[ToolSpec]
    call_tool: Callable[[str, dict[str, Any]], str]  # returns the text the model sees
    model: str
    max_turns: int
    max_budget_usd: float
    effort: str | None = None


@dataclass
class AgentResult:
    reply: str  # the agent's last message to the customer
    cost_usd: float
    input_tokens: int = 0
    output_tokens: int = 0
    num_turns: int = 0
    stop: str = "completed"  # completed, max_turns, max_budget, error, service_error
    error: str | None = None
    messages: list[str] = field(default_factory=list)  # every text the agent wrote


AgentFn = Callable[[AgentRequest], AgentResult]

# Why Claude Code ended a run, when the model call was the reason.
SERVICE_REASONS = ("api_error", "model_error")


def _error_stop(status: int | None, reason: str | None, text: str) -> str:
    """Whether an error result is a failure of the provider or of the agent.

    Older versions of Claude Code give neither a status nor a reason. Nothing then shows that the
    agent failed, so it counts as a failure of the service.
    """
    if is_rejected_request(status, text):
        return "error"
    if status is not None or reason is None or reason in SERVICE_REASONS:
        return "service_error"
    return "error"


def _isolated_env() -> dict[str, str]:
    """Blank the ``CLAUDE_*`` variables a host Claude Code session exports.

    A process started from inside Claude Code inherits its session, plugin and tool
    naming settings (for example ``CLAUDE_AGENT_SDK_MCP_NO_PREFIX``); the agent under
    test must not. ``CLAUDE_CONFIG_DIR`` is kept: it says where the login lives.
    """
    return {k: "" for k in os.environ if k.startswith("CLAUDE_") and k != "CLAUDE_CONFIG_DIR"}


def _sdk_agent_fn() -> AgentFn:
    """The real agent: one Claude Agent SDK query per task."""
    import anyio
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeAgentOptions,
        ResultMessage,
        TextBlock,
        create_sdk_mcp_server,
        query,
        tool,
    )

    def run(request: AgentRequest) -> AgentResult:
        def handler(name: str) -> Callable[[dict[str, Any]], Any]:
            async def call(args: dict[str, Any]) -> dict[str, Any]:
                text = request.call_tool(name, args)
                return {"content": [{"type": "text", "text": text or "(empty)"}]}

            return call

        server = create_sdk_mcp_server(
            SERVER,
            tools=[
                tool(spec.name, spec.description, spec.input_schema)(handler(spec.name))
                for spec in request.tools
            ],
        )
        texts: list[str] = []
        result: dict[str, Any] = {}

        async def main(cwd: str) -> None:
            options = ClaudeAgentOptions(
                system_prompt=request.system_prompt,
                mcp_servers={SERVER: server},
                strict_mcp_config=True,
                tools=[],
                allowed_tools=[f"mcp__{SERVER}__{spec.name}" for spec in request.tools],
                permission_mode="dontAsk",
                setting_sources=[],
                model=request.model,
                max_turns=request.max_turns,
                max_budget_usd=request.max_budget_usd,
                cwd=cwd,
                extra_args={"no-session-persistence": None},
                effort=cast(Any, request.effort),
                env=_isolated_env(),
            )
            async for message in query(prompt=request.prompt, options=options):
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, TextBlock) and block.text.strip():
                            texts.append(block.text)
                elif isinstance(message, ResultMessage):
                    result["message"] = message

        with tempfile.TemporaryDirectory(prefix="hel-tau-") as cwd:
            try:
                anyio.run(main, cwd)
            except Exception:
                # After an error result Claude Code also exits with an error code, and the SDK
                # raises. The result already says what happened, for example a reached limit.
                if "message" not in result or not result["message"].is_error:
                    raise
        message = result.get("message")
        if message is None:
            return AgentResult(
                reply="", cost_usd=0.0, stop="service_error", error="no result message"
            )
        usage = message.usage or {}
        subtype = str(message.subtype)
        details = "; ".join(filter(None, [message.result, *(message.errors or [])]))
        stop = (
            "max_turns"
            if subtype == "error_max_turns"
            else "max_budget"
            if subtype == "error_max_budget_usd"
            else _error_stop(message.api_error_status, message.terminal_reason, details)
            if message.is_error
            else "completed"
        )
        return AgentResult(
            reply=texts[-1] if texts else (message.result or ""),
            cost_usd=float(message.total_cost_usd or 0.0),
            input_tokens=int(usage.get("input_tokens", 0))
            + int(usage.get("cache_read_input_tokens", 0))
            + int(usage.get("cache_creation_input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            num_turns=int(message.num_turns),
            stop=stop,
            error=None if stop == "completed" else ": ".join(filter(None, [subtype, details])),
            messages=texts,
        )

    return run


class TauRetailSDKAdapter:
    agent_id = "tau-retail-sdk"
    stateful = True
    deterministic = False
    repeats = 3
    max_workers = 4  # each run is a Claude Code process

    def __init__(self) -> None:
        self.agent_fn: AgentFn | None = None
        self._lock = threading.Lock()
        self._fixtures: dict[Path, dict[str, Any]] = {}

    # ------------------------------------------------------------ harness

    @staticmethod
    def policy(harness: Harness) -> ModelPolicy:
        return ModelPolicy.model_validate(harness.yaml(MODEL))

    @staticmethod
    def descriptions(harness: Harness) -> dict[str, str]:
        raw = yaml.safe_load(harness.read(TOOL_DESCRIPTIONS))
        if not isinstance(raw, dict):
            raise ValueError(f"{TOOL_DESCRIPTIONS} must map tool names to descriptions")
        if set(map(str, raw)) != set(TOOL_NAMES):
            raise ValueError(
                f"{TOOL_DESCRIPTIONS} must describe exactly {list(TOOL_NAMES)}; "
                f"got {sorted(map(str, raw))}"
            )
        out = {str(k): v.strip() for k, v in raw.items() if isinstance(v, str)}
        empty = [t for t in TOOL_NAMES if not out.get(t)]
        if empty:
            raise ValueError(f"{TOOL_DESCRIPTIONS}: empty description for {empty}")
        return out

    def validate(self, harness: Harness) -> list[str]:
        errors: list[str] = []
        for check in (self.policy, self.descriptions):
            try:
                check(harness)
            except Exception as exc:
                errors.append(str(exc))
        for rel in (SYSTEM, POLICY):
            if not harness.files.get(rel, "").strip():
                errors.append(f"{rel} is empty")
        return errors

    # ------------------------------------------------------------ tools

    def _fixture(self, fixture_dir: Path) -> dict[str, Any]:
        with self._lock:
            if fixture_dir not in self._fixtures:
                self._fixtures[fixture_dir] = read_json(fixture_dir / "catalog.json")
            return self._fixtures[fixture_dir]

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        if world is None:
            raise ValueError("the tau-retail agent needs a simulated world (task.world)")
        return make_tools(world, self._fixture(fixture_dir))

    def fixture_sha(self, fixture_dir: Path) -> str:
        path = fixture_dir / "catalog.json"
        on_disk = sha256_file(path) if path.is_file() else "missing"
        return sha256_text(on_disk + domain_sha())

    # ------------------------------------------------------------ run

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        if gateway.mode == "replay":
            raise ReplayUnsupported(
                "the Agent SDK keeps model calls inside Claude Code, so they are not in the "
                "cassette; event playback would call the model again"
            )
        policy = self.policy(harness)
        descriptions = self.descriptions(harness)
        schemas = input_schemas()
        stopped: list[ToolError] = []

        def call_tool(name: str, args: dict[str, Any]) -> str:
            if stopped:  # the run is over; tell the model so it ends quickly
                return "Error: the session has ended"
            try:
                output = gateway.call(name, args)
            except ToolError as exc:  # budget, denied write or a diverged fork
                stopped.append(exc)
                return "Error: the session has ended"
            return str(output.get("text", json.dumps(output)))

        request = AgentRequest(
            system_prompt=harness.read(SYSTEM).strip() + "\n\n" + harness.read(POLICY).strip(),
            prompt=task.query,
            tools=[ToolSpec(n, descriptions[n], schemas[n]) for n in TOOL_NAMES],
            call_tool=call_tool,
            model=policy.model,
            max_turns=policy.max_turns,
            max_budget_usd=harness.manifest.budgets.max_cost_units,
            effort=policy.effort,
        )
        with recorder.span("agent.sdk", input={"model": policy.model}) as span:
            # The SDK owns individual model calls. Its declared per-run USD cap is
            # the only safe reservation boundary available to HEL.
            with reserve_declared("agent.sdk", request.max_budget_usd) as reservation:
                try:
                    with service_call():
                        with self._lock:
                            if self.agent_fn is None:
                                self.agent_fn = _sdk_agent_fn()
                            agent_fn = self.agent_fn
                        result = agent_fn(request)
                except ServiceFailure:
                    if stopped:  # The run was already over, by a limit or a refused call.
                        raise stopped[0] from None
                    raise
                if reservation is not None:
                    # A run can cost slightly more than its own limit. It is over and paid, so its
                    # result counts. The ledger keeps the overrun and refuses the next call.
                    with suppress(SpendLimitReached):
                        reservation.commit(result.cost_usd)
            span.cost_units = result.cost_usd
            span.output = {
                "num_turns": result.num_turns,
                "stop": result.stop,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "error": result.error,
            }
        # The SDK reports cost per query, not per call: book it once, after the run.
        # Latency is an estimate from output tokens, as for the other model adapters:
        # wall time of a Claude Code process would add jitter to every comparison.
        gateway.cost_units += result.cost_usd
        gateway.latency_ms += 200.0 * max(1, result.num_turns) + 4.0 * result.output_tokens
        if stopped:
            raise stopped[0]
        if result.stop == "max_budget":
            raise BudgetExceeded(f"max_budget_usd={request.max_budget_usd} reached")
        if result.stop == "service_error":
            raise ServiceFailure(f"agent error: {result.error}")
        if result.stop == "error":
            raise RuntimeError(f"agent error: {result.error}")
        writes = [e.tool for e in gateway.recorded if e.tool in WRITES]
        return AgentOutput(
            results=writes,
            metadata={
                "reply": result.reply,
                "stop": result.stop,
                "num_turns": result.num_turns,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "cost_usd": result.cost_usd,
            },
        )

    # ------------------------------------------------------------ diagnostics

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        return diagnostics.diagnose(scored, spans)

    def artifact_hints(self) -> dict[str, list[str]]:
        return diagnostics.ARTIFACT_HINTS


SURFACE_GUIDE = """The executor is a Claude Agent SDK agent (frozen model) acting as a retail
customer-service agent on the tau-bench retail domain. It gets the customer's whole
brief in one message, written in the second person ("You are ..."), and acts through
16 tools: lookups (find user, get user, order and product details, list product types),
writes (cancel, modify address, items or payment of a pending order, return or exchange
items of a delivered order, modify the user's address), calculate, think and transfer
to a human. It cannot ask the customer anything. Success is the final state of the
customer's records, compared with what the gold actions of tau-bench leave behind,
plus any value the task requires in the agent's last message.

Editable files:
- prompts/system.md: how to read the brief, when to act, how to finish.
- prompts/policy.md: the retail policy (tau-bench's wiki at version 0.1.0).
- prompts/tools.yaml: one description per tool (the input schemas are fixed).

Cost is USD as reported by the Agent SDK; a longer prompt costs on every turn.
"""
