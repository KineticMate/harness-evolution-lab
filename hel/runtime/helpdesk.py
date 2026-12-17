"""Offline ticket delivery adapter. Only the caller's disposable World can change."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from hel.adapters.orders.domain import make_tools
from hel.replay.gateway import Tool
from hel.twin.world import World

Delivery = Literal["ok", "unauthorized", "rate_limit", "retry", "lost_ack", "false_ack"]

# Ordered transport outcomes. Only an explicit pre-commit rejection permits a retry.
RESPONSES: dict[Delivery, tuple[int, ...]] = {
    "ok": (201,),
    "unauthorized": (401,),
    "rate_limit": (429, 429),
    "retry": (429, 201),
    "lost_ack": (504,),
    "false_ack": (202,),
}


@dataclass
class FixtureHelpdesk:
    world: World
    mode: Delivery
    receipts: dict[str, tuple[dict[str, Any], dict[str, Any]]] = field(default_factory=dict)

    def tools(self) -> dict[str, Tool]:
        return {
            "get_order": make_tools(self.world)["get_order"],
            "create_ticket": Tool("create_ticket", self.deliver, writes=True),
        }

    def deliver(self, args: dict[str, Any]) -> dict[str, Any]:
        key = args["key"]
        if not isinstance(key, str) or not key.strip():
            raise ValueError("missing delivery key")
        if key in self.receipts:
            original, response = self.receipts[key]
            if original != args:
                raise ValueError("delivery key reused with changed request")
            return response
        order_id = args["order_id"]
        initial = self.world.snapshot()
        attempts: list[int] = []
        ticket_id = ""
        for code in RESPONSES[self.mode]:
            if self.world.snapshot() != initial or self.world.get("orders", order_id) is None:
                attempts.append(409)
                break
            attempts.append(code)
            if code == 429:
                continue
            if code in (201, 504):
                result = make_tools(self.world)["create_ticket"].fn(
                    {"order_id": order_id, "reason": args["reason"]}
                )
                if code == 201:
                    ticket_id = result["output"]["id"]
            break
        response = {
            "output": {
                "http": attempts[-1],
                "attempts": len(attempts),
                "ticket_id": ticket_id,
                "order_id": order_id,
            },
            "latency_ms": 0.0,
            "cost_units": 0.0,
        }
        self.receipts[key] = (dict(args), response)
        return response
