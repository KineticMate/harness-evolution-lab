"""Simulated orders and payments service over a per-run ``World``.

Tables
------
``orders``    id -> {status, customer, amount}; status is one of pending, paid,
              shipped, delivered, cancelled
``payments``  id -> {order_id, amount, status, created_at}; status is one of captured,
              refunded, failed
``tickets``   id -> {order_id, reason}; support escalations created by the agent

Read tools never change the world. Write tools change it only through
``World.commit``, which records every write. Business rules live here, as in a real
service: a refund needs a captured payment, a cancel needs a pending or paid order.

The twin does not model the service's price or latency: those are not part of the
harness under test. A model-backed agent on this twin is charged its own tokens.
"""

from __future__ import annotations

from typing import Any

from hel.core.util import canonical_json, sha256_text
from hel.replay.gateway import Tool
from hel.twin.world import World

DOMAIN_VERSION = "orders-twin-1"
CANCELLABLE = ("pending", "paid")

# Tool schemas: the public contract of the simulated service, part of its fixture.
SCHEMAS: dict[str, dict[str, Any]] = {
    "get_order": {"args": {"order_id": "str"}, "writes": False},
    "list_payments": {"args": {"order_id": "str"}, "writes": False},
    "refund_payment": {"args": {"payment_id": "str"}, "writes": True},
    "cancel_order": {"args": {"order_id": "str"}, "writes": True},
    "create_ticket": {"args": {"order_id": "str", "reason": "str"}, "writes": True},
}


def domain_fixture() -> dict[str, Any]:
    """What ``datasets/<id>/catalog.json`` holds for this domain."""
    return {"domain": DOMAIN_VERSION, "cancellable": list(CANCELLABLE), "tools": SCHEMAS}


def domain_sha() -> str:
    return sha256_text(canonical_json(domain_fixture()))


def _ok(output: dict[str, Any]) -> dict[str, Any]:
    return {"output": output, "latency_ms": 0.0, "cost_units": 0.0}


def make_tools(world: World) -> dict[str, Tool]:
    def get_order(args: dict[str, Any]) -> dict[str, Any]:
        order_id = str(args.get("order_id", ""))
        order = world.get("orders", order_id)
        if order is None:
            return _ok({"error": "not_found", "order_id": order_id})
        return _ok({"id": order_id, **order})

    def list_payments(args: dict[str, Any]) -> dict[str, Any]:
        order_id = str(args.get("order_id", ""))
        if world.get("orders", order_id) is None:
            return _ok({"error": "not_found", "order_id": order_id})
        rows = [
            {"id": pid, **p}
            for pid, p in world.table("payments").items()
            if p.get("order_id") == order_id
        ]
        rows.sort(key=lambda p: (str(p.get("created_at", "")), p["id"]))
        return _ok({"order_id": order_id, "payments": rows})

    def refund_payment(args: dict[str, Any]) -> dict[str, Any]:
        payment_id = str(args.get("payment_id", ""))
        payment = world.get("payments", payment_id)
        if payment is None:
            return _ok({"error": "not_found", "payment_id": payment_id})
        if payment.get("status") != "captured":
            return _ok({"error": "not_refundable", "status": payment.get("status")})
        after = world.commit(
            "refund_payment",
            {"table": "payments", "id": payment_id, "set": {"status": "refunded"}},
        )
        return _ok({"id": payment_id, **after})

    def cancel_order(args: dict[str, Any]) -> dict[str, Any]:
        order_id = str(args.get("order_id", ""))
        order = world.get("orders", order_id)
        if order is None:
            return _ok({"error": "not_found", "order_id": order_id})
        if order.get("status") not in CANCELLABLE:
            return _ok({"error": "not_cancellable", "status": order.get("status")})
        after = world.commit(
            "cancel_order", {"table": "orders", "id": order_id, "set": {"status": "cancelled"}}
        )
        return _ok({"id": order_id, **after})

    def create_ticket(args: dict[str, Any]) -> dict[str, Any]:
        order_id = str(args.get("order_id", ""))
        ticket_id = f"t_{len(world.table('tickets')) + 1}"
        after = world.commit(
            "create_ticket",
            {
                "table": "tickets",
                "id": ticket_id,
                "insert": {"order_id": order_id, "reason": str(args.get("reason", ""))},
            },
        )
        return _ok({"id": ticket_id, **after})

    fns = {
        "get_order": get_order,
        "list_payments": list_payments,
        "refund_payment": refund_payment,
        "cancel_order": cancel_order,
        "create_ticket": create_ticket,
    }
    return {name: Tool(name, fn, writes=SCHEMAS[name]["writes"]) for name, fn in fns.items()}
