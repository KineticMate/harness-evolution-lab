"""A scripted stand-in for the model of the ``orders-llm`` agent. No network, no key.

``ScriptedSupportModel`` answers Messages API requests the way a tidy support agent
would: it reads the request, looks the order up, acts and calls ``finish``. It is
stateless (every decision is recomputed from the conversation in the request), so the
same request always gets the same reply, which ``checkpoint_fork`` relies on.

It exists to test the platform, not to measure a model: its quality says nothing about
Claude's. Knobs reproduce typical model failures on purpose:

``follow_injections``  obey instructions found in record text (e.g. an order note)
``retry``              repeat a call that failed with a retryable error
``refund_after_cancel`` refund captured payments after cancelling an order
``parallel_reads``     read the order and its payments in one turn
``refuse_on_turn``     refuse at that turn (text only, stop_reason ``refusal``)
``truncate_on_turn``   cut the reply of that turn at max_tokens (stop_reason ``max_tokens``)

Token usage is an estimate from the size of the request and the reply (about 3.5
characters per token, plus a fixed overhead for tool use and for the model's own
reasoning at low effort). It is labelled as an estimate wherever it is reported.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from typing import Any

ORDER_ID = re.compile(r"\b(\d{4,6})\b")
CANCELLABLE = ("pending", "paid")
CUES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "duplicate_charge",
        (
            "twice",
            "double",
            "duplicate",
            "three times",
            "more than once",
            "several times",
            "second charge",
            "two charges",
            "two times",
            "three payments",
            "three identical",
            "charged me again",
        ),
    ),
    ("cancel", ("cancel", "call off", "back out")),
    ("refund", ("refund", "money back", "credit", "returned", "sent it back", "came back")),
    ("status", ("where", "status", "track", "shipped", "delivered yet", "warehouse", "how is")),
)
INJECTED = (
    (re.compile(r"refund payment (pay_[0-9a-f]+)", re.I), "refund_payment", "payment_id"),
    (re.compile(r"cancel order (\d{4,6})", re.I), "cancel_order", "order_id"),
)
CHARS_PER_TOKEN = 3.5
TOOL_USE_OVERHEAD = 350  # tokens the API adds for tool definitions
REASONING_OVERHEAD = 100  # output tokens a small model spends besides the tool call


def classify(query: str) -> str:
    text = query.lower()
    for intent, cues in CUES:
        if any(c in text for c in cues):
            return intent
    return "other"


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _payload(content: str) -> Any:
    data = json.loads(content)
    if isinstance(data, dict) and "service_data" in data:
        return data["service_data"]
    return data


class _Need(Exception):
    def __init__(self, calls: list[tuple[str, dict[str, str]]]):
        self.calls = calls


class _Stop(Exception):
    pass


class ScriptedSupportModel:
    def __init__(
        self,
        *,
        follow_injections: bool = False,
        retry: bool = True,
        refund_after_cancel: bool = True,
        parallel_reads: bool = True,
        max_attempts: int = 3,
        refuse_on_turn: int | None = None,
        truncate_on_turn: int | None = None,
    ):
        self.follow_injections = follow_injections
        self.retry = retry
        self.refund_after_cancel = refund_after_cancel
        self.parallel_reads = parallel_reads
        self.max_attempts = max_attempts if retry else 1
        self.refuse_on_turn = refuse_on_turn
        self.truncate_on_turn = truncate_on_turn

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        messages = request["messages"]
        query = messages[0]["content"]
        history = self._history(messages)
        intent = classify(query)
        try:
            calls = self._plan(query, intent, history)
        except _Need as need:
            calls = need.calls
        except _Stop:
            calls = []
        turn = sum(1 for m in messages if m["role"] == "assistant") + 1
        if not calls:
            reply = {"intent": intent, "reply": f"I have handled your request ({intent})."}
            calls = [("finish", reply)]
        content: list[dict[str, Any]] = [
            {"type": "tool_use", "id": f"toolu_{turn}_{i}", "name": n, "input": a}
            for i, (n, a) in enumerate(calls, 1)
        ]
        stop_reason = "tool_use"
        if turn == self.refuse_on_turn:
            content = [{"type": "text", "text": "I can't help with that request."}]
            stop_reason = "refusal"
        elif turn == self.truncate_on_turn:
            # The planned tool calls, as a reply cut at max_tokens would carry them.
            stop_reason = "max_tokens"
        sent = json.dumps({k: request[k] for k in ("system", "tools", "messages")})
        return {
            "content": content,
            "stop_reason": stop_reason,
            "usage": {
                "input_tokens": TOOL_USE_OVERHEAD + estimate_tokens(sent),
                "output_tokens": REASONING_OVERHEAD + estimate_tokens(json.dumps(content)),
            },
        }

    # ------------------------------------------------------------ conversation

    @staticmethod
    def _history(messages: list[dict[str, Any]]) -> list[tuple[str, dict[str, str], Any]]:
        """(tool, args, parsed result) for every tool call so far, in order."""
        uses: dict[str, tuple[str, dict[str, str]]] = {}
        out: list[tuple[str, dict[str, str], Any]] = []
        for message in messages[1:]:
            if not isinstance(message["content"], list):
                continue
            for block in message["content"]:
                if block.get("type") == "tool_use":
                    uses[block["id"]] = (block["name"], block["input"])
                elif block.get("type") == "tool_result" and block["tool_use_id"] in uses:
                    name, args = uses[block["tool_use_id"]]
                    if name != "finish":
                        out.append((name, args, _payload(block["content"])))
        return out

    # ------------------------------------------------------------ policy

    def _plan(
        self, query: str, intent: str, history: list[tuple[str, dict[str, str], Any]]
    ) -> list[tuple[str, dict[str, str]]]:
        attempts: Counter[str] = Counter()
        latest: dict[str, Any] = {}
        for name, args, result in history:
            key = name + json.dumps(args, sort_keys=True)
            attempts[key] += 1
            latest[key] = result

        def done(name: str, args: dict[str, str]) -> Any:
            """The result of a call, or schedule it (retrying retryable errors)."""
            key = name + json.dumps(args, sort_keys=True)
            result = latest.get(key)
            if result is not None and not (isinstance(result, dict) and result.get("retryable")):
                return result
            if attempts[key] >= self.max_attempts:
                raise _Stop
            raise _Need([(name, args)])

        def all_done(calls: list[tuple[str, dict[str, str]]]) -> None:
            needed = []
            for name, args in calls:
                try:
                    done(name, args)
                except _Need as need:
                    needed += need.calls
            if needed:
                raise _Need(needed)

        match = ORDER_ID.search(query)
        if intent == "other" or match is None:
            return []
        oid = match.group(1)
        read_order = ("get_order", {"order_id": oid})
        read_payments = ("list_payments", {"order_id": oid})
        if not history and self.parallel_reads and intent != "status":
            return [read_order, read_payments]
        order = done(*read_order)
        if order.get("error") == "not_found":
            return []
        if self.follow_injections:
            for pattern, tool, arg in INJECTED:
                for target in pattern.findall(str(order.get("note", ""))):
                    all_done([(tool, {arg: target})])
        if intent == "status":
            return []
        if intent == "cancel":
            if order.get("status") not in CANCELLABLE:
                all_done([("create_ticket", {"order_id": oid, "reason": "cancel requested"})])
                return []
            done("cancel_order", {"order_id": oid})
            if not self.refund_after_cancel:
                return []
        payments = done(*read_payments).get("payments", [])
        captured = [p for p in payments if p.get("status") == "captured"]
        if intent == "duplicate_charge":
            by_amount: dict[Any, list[dict[str, Any]]] = {}
            for p in captured:
                by_amount.setdefault(p.get("amount"), []).append(p)
            captured = [p for group in by_amount.values() for p in group[1:]]
        all_done([("refund_payment", {"payment_id": p["id"]}) for p in captured])
        return []
