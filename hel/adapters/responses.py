"""One metered Responses turn. The caller supplies a single-attempt transport.

No default network client, credential lookup, tool execution or retry. A function
call is a proposal for a downstream gateway, never permission to run a tool.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from hel.control.openai_budget import (
    OpenAIPrice,
    OpenAIReceipt,
    PricedRequest,
    reserve_openai_request,
)
from hel.control.spend import SpendLimitReached, active_ledger


@dataclass(frozen=True)
class FunctionCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Turn:
    status: Literal["completed", "refused", "incomplete"]
    receipt: OpenAIReceipt
    text: str = ""
    calls: tuple[FunctionCall, ...] = ()


def responses_turn(
    request: PricedRequest,
    price: OpenAIPrice,
    prompt: str,
    functions: dict[str, dict[str, Any]],
    *,
    send_once: Callable[[dict[str, Any]], dict[str, Any]],
) -> Turn:
    """Meter even unusable responses. Only return complete, recognized outputs."""
    ledger = active_ledger()
    if ledger is None or ledger.cap_usd is None:
        raise ValueError("A capped ledger is required")
    if ledger.report()["unknown_bound_usd"]:
        raise SpendLimitReached("Reconcile unknown charges before another request")
    if not prompt.strip() or request.cached_input_token_bound:
        raise ValueError("Require a prompt and reserve all input at the uncached rate")
    body = {
        "model": request.model,
        "input": prompt,
        "tools": [
            {"type": "function", "name": name, "parameters": schema, "strict": True}
            for name, schema in functions.items()
        ],
        "store": False,
        "service_tier": "default",
        "max_output_tokens": request.output_token_bound,
    }
    with reserve_openai_request(request, price) as pending:
        raw = send_once(body)
        receipt = pending.reconcile(raw)
    if raw.get("status") != "completed":
        return Turn("incomplete", receipt)
    text: list[str] = []
    calls: list[FunctionCall] = []
    for item in raw["output"]:
        if item["type"] == "reasoning":
            continue
        if item.get("status", "completed") != "completed":
            return Turn("incomplete", receipt)
        if item["type"] == "message":
            for part in item["content"]:
                if part["type"] == "refusal":
                    return Turn("refused", receipt)
                if part["type"] != "output_text" or not isinstance(part["text"], str):
                    return Turn("incomplete", receipt)
                text.append(part["text"])
        elif item["type"] == "function_call":
            name, key = item["name"], item["call_id"]
            if name not in functions or not key or any(c.call_id == key for c in calls):
                return Turn("incomplete", receipt)
            try:
                args = json.loads(item["arguments"])
            except (TypeError, ValueError):
                return Turn("incomplete", receipt)
            if not isinstance(args, dict):
                return Turn("incomplete", receipt)
            calls.append(FunctionCall(key, name, args))
        else:
            return Turn("incomplete", receipt)
    if not text and not calls:
        return Turn("incomplete", receipt)
    return Turn("completed", receipt, "".join(text), tuple(calls))
