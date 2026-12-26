"""LLM-driven search agent: a model in a tool loop, steered by an editable harness.

The model decides what to search for, reads the results and submits up to five
product ids. The harness is its system prompt, the description of its search tool
and a context policy. The model itself is frozen (``policies/model.yaml``).

Both the model and the catalog are reached through the ToolGateway, so every model
response lands in the tool cassette and ``event_playback`` replays a run without
calling the provider.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hel.adapters.search.index import fixture_sha, make_tools
from hel.adapters.search.text import tokenize
from hel.adapters.search_llm import diagnostics
from hel.control.spend import reserve_model_call
from hel.core.adapter import service_call
from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.twin.world import World

SYSTEM = "prompts/system.md"
TOOL_DESCRIPTION = "prompts/tool-catalog-search.md"
CONTEXT = "policies/context.yaml"
MODEL = "policies/model.yaml"

# USD per million tokens (input, output). Used only to turn usage into cost. Every model
# a harness or a tier study names needs an entry: without a price a run cannot be
# costed or capped.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-fable-5-2": (8.00, 40.00),
}
# Fixed retrieval settings: the catalog side is not part of this harness.
RETRIEVAL = {
    "field_weights": {"title": 2.0, "category": 1.0, "description": 0.5, "attributes": 1.0},
    "k1": 1.2,
    "b": 0.75,
}
TOP_K = 5

Field_ = Literal["title", "category", "material", "size", "color", "price", "stock"]


class _Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ContextPolicy(_Policy):
    results_per_search: int = Field(5, ge=1, le=20)
    max_model_turns: int = Field(3, ge=1, le=8)
    show_fields: list[Field_] = ["title", "category"]
    # Fields the agent may ask for per search (tool argument `fields`). Empty: the tool
    # has no such argument. Lets a harness pay for attributes only when a request needs them.
    on_request_fields: list[Field_] = []


class ModelPolicy(_Policy):
    model: str
    max_tokens: int = Field(2000, ge=256, le=8000)
    effort: Literal["low", "medium", "high"] = "low"


def _anthropic_model_fn() -> Callable[[dict[str, Any]], dict[str, Any]]:
    try:
        import anthropic
    except ImportError as exc:
        raise RuntimeError(
            "the search-llm agent needs the Anthropic SDK: pip install -e '.[llm]'"
        ) from exc
    client = anthropic.Anthropic(max_retries=0)

    def call(request: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        response = client.messages.create(**request)
        return {
            "content": [b.model_dump(mode="json", exclude_none=True) for b in response.content],
            "stop_reason": response.stop_reason,
            "usage": {
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
            },
            "wall_ms": round((time.monotonic() - started) * 1000),
        }

    return call


class SearchLLMAdapter:
    agent_id = "search-llm"
    stateful = False
    deterministic = False
    repeats = 3
    max_workers = 16

    def __init__(self) -> None:
        # Replaceable in tests. Returns {"content", "stop_reason", "usage"}.
        self.model_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None

    # ------------------------------------------------------------ harness

    def _policies(self, harness: Harness) -> tuple[ContextPolicy, ModelPolicy]:
        return (
            ContextPolicy.model_validate(harness.yaml(CONTEXT)),
            ModelPolicy.model_validate(harness.yaml(MODEL)),
        )

    def validate(self, harness: Harness) -> list[str]:
        errors: list[str] = []
        try:
            _, model = self._policies(harness)
            if model.model not in PRICES:
                errors.append(f"no price entry for model {model.model!r}")
        except Exception as exc:
            errors.append(str(exc))
        for rel in (SYSTEM, TOOL_DESCRIPTION):
            if not harness.files.get(rel, "").strip():
                errors.append(f"{rel} is empty")
        return errors

    # ------------------------------------------------------------ tools

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        catalog = make_tools(fixture_dir)["catalog_search"]

        def search(args: dict[str, Any]) -> dict[str, Any]:
            result = catalog.fn(args)
            return {**result, "cost_units": 0.0}  # cost of this agent is model usage, in USD

        def model(args: dict[str, Any]) -> dict[str, Any]:
            with reserve_model_call("agent.model", args, PRICES) as reservation:
                with service_call():
                    if self.model_fn is None:
                        self.model_fn = _anthropic_model_fn()
                    output = self.model_fn(args)
                usage = output["usage"]
                price_in, price_out = PRICES[args["model"]]
                cost = (usage["input_tokens"] * price_in + usage["output_tokens"] * price_out) / 1e6
                if reservation is not None:
                    reservation.commit(cost)
            return {
                "output": output,
                "cost_units": cost,
                # Wall time is jittery; a token-based estimate keeps paired runs comparable.
                "latency_ms": 200.0 + 4.0 * usage["output_tokens"],
            }

        return {"catalog_search": Tool("catalog_search", search), "model": Tool("model", model)}

    def fixture_sha(self, fixture_dir: Path) -> str:
        return fixture_sha(fixture_dir)

    # ------------------------------------------------------------ agent loop

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        context, model = self._policies(harness)
        search_schema: dict[str, Any] = {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        }
        if context.on_request_fields:
            search_schema["properties"]["fields"] = {
                "type": "array",
                "items": {"type": "string", "enum": list(context.on_request_fields)},
                "description": "Extra fields to return for this search; [] for none.",
            }
            search_schema["required"] = ["query", "fields"]
        tools = [
            {
                "name": "catalog_search",
                "description": harness.read(TOOL_DESCRIPTION).strip(),
                "input_schema": search_schema,
                "strict": True,
            },
            {
                "name": "submit_results",
                "description": f"Submit the final answer: up to {TOP_K} product ids, best first.",
                "input_schema": {
                    "type": "object",
                    "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
                    "required": ["ids"],
                    "additionalProperties": False,
                },
                "strict": True,
            },
        ]
        messages: list[dict[str, Any]] = [{"role": "user", "content": task.query}]
        submitted: list[str] | None = None
        searches: list[str] = []
        turns = 0
        with recorder.span("agent.run", input={"query": task.query}) as root:
            while submitted is None and turns < context.max_model_turns:
                turns += 1
                reply = gateway.call(
                    "model",
                    {
                        "model": model.model,
                        "max_tokens": model.max_tokens,
                        "output_config": {"effort": model.effort},
                        "system": harness.read(SYSTEM).strip(),
                        "tools": tools,
                        "messages": messages,
                    },
                    operation="model.call",
                )
                messages.append({"role": "assistant", "content": reply["content"]})
                calls = [b for b in reply["content"] if b.get("type") == "tool_use"]
                if not calls:
                    break
                results: list[dict[str, Any]] = []
                for call in calls:
                    payload, is_error = self._handle(call, gateway, context, searches)
                    if call["name"] == "submit_results" and not is_error:
                        submitted = payload
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call["id"],
                            "content": json.dumps(payload),
                            **({"is_error": True} if is_error else {}),
                        }
                    )
                messages.append({"role": "user", "content": results})
            output = AgentOutput(
                results=submitted or [],
                metadata={
                    "submitted": submitted is not None,
                    "model_turns": turns,
                    "searches": searches,
                },
            )
            root.output = output.model_dump()
            return output

    def _handle(
        self,
        call: dict[str, Any],
        gateway: ToolGateway,
        context: ContextPolicy,
        searches: list[str],
    ) -> tuple[Any, bool]:
        args = call.get("input") or {}
        if call["name"] == "submit_results":
            ids = args.get("ids")
            if not isinstance(ids, list):
                return "ids must be a list of product ids", True
            return list(dict.fromkeys(str(i) for i in ids))[:TOP_K], False
        if call["name"] == "catalog_search":
            query = args.get("query")
            if not isinstance(query, str) or not query.strip():
                return "query must be a non-empty string", True
            searches.append(query)
            terms = [[t, 1.0] for t in dict.fromkeys(tokenize(query))]
            if not terms:
                return [], False
            found = gateway.call(
                "catalog_search", {"terms": terms, "pool": context.results_per_search, **RETRIEVAL}
            )["results"]
            raw = args.get("fields")
            asked: list[Any] = raw if isinstance(raw, list) else []
            shown = list(context.show_fields) + [
                f for f in context.on_request_fields if f in asked and f not in context.show_fields
            ]
            return [
                {
                    "id": r["id"],
                    **{
                        f: value
                        for f in shown
                        if (value := r.get(f, r["attributes"].get(f))) not in (None, "")
                    },
                }
                for r in found
            ], False
        return f"unknown tool {call['name']}", True

    # ------------------------------------------------------------ diagnostics

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        return diagnostics.diagnose(scored, spans, fixture_dir)

    def artifact_hints(self) -> dict[str, list[str]]:
        return diagnostics.ARTIFACT_HINTS


SURFACE_GUIDE = """The executor is a language model (frozen, small) acting as a product search agent
over a fixed office and shipping supplies catalog. For each user request it runs a tool loop:
it may call catalog_search(query) several times, reads the results, and must finish by calling
submit_results(ids) with at most 5 product ids, best first. If it never calls submit_results
the task fails.

catalog_search is a keyword (BM25) search over product title, category, description and
attributes. It is lexical: it has no synonyms and no understanding of negation, so a query
word such as "without" is ignored and "pvc" in the query attracts pvc products.

Editable files:
prompts/system.md               the agent's system prompt (free text)
prompts/tool-catalog-search.md  the description of catalog_search shown to the agent (free text)
policies/context.yaml
  results_per_search: 1..20     how many results each search returns to the agent
  max_model_turns: 1..8         model calls allowed per task, including the final submit
  show_fields: subset of [title, category, material, size, color, price, stock]
                                fields shown per result on every search (id is always shown)
  on_request_fields: subset of the same list (default [])
                                when non-empty, catalog_search gains a required argument
                                `fields` (a list, possibly empty) and returns the listed
                                fields for that one search in addition to show_fields. The
                                agent only uses it well if the prompt or the tool
                                description says when to ask for which field.

Cost is the agent's token usage. Every model turn resends the whole conversation so far,
so each extra turn pays again for the system prompt, the tool descriptions and every earlier
search result; input tokens therefore grow quickly with turns and with result size. Output
tokens cost five times as much as input tokens. The agent may issue several catalog_search
calls in one model turn; that is much cheaper than spreading the same searches over several
turns. A longer prompt, more results per search and more fields also cost more, and a
candidate whose mean cost exceeds the baseline by more than the configured cap is rejected
regardless of quality.

Latency is estimated per model call as 200 ms plus 4 ms per output token, summed over the
task, and the gate caps the 95th percentile across tasks. Long replies on a few tasks (long
reasoning text, verbose final answers) raise p95 even when mean cost is flat.

Success per task: enough of the wanted product kinds appear among the 5 submitted items and
no forbidden item (one that violates a negative constraint stated by the user) is submitted.
Availability is a constraint only when the user asks for it ("in stock", "available now",
"can ship today"). Otherwise a matching product is a correct answer whatever its stock
status, including "out of stock" and "discontinued", and leaving it out is a failure.
Tasks include broad needs that require several different product kinds, exact product
lookups, requests for several variants of one product, requests phrased with words the
catalog does not use, and requests with constraints on material, size, price or availability,
alone or combined. Product attributes are material, size, color, price (GBP) and stock
("in stock", "out of stock", "discontinued"); not every product has every attribute."""
