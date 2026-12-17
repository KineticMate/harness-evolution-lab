"""The tau-bench retail tools, re-implemented over a per-task simulated world.

Semantics follow the tau-bench tool code (``data/SOURCE.md``): the same checks, the
same error strings and the same state changes. Outputs are the text tau-bench returns
(an order as JSON, a user id, or ``Error: ...``), wrapped as ``{"text": ...}``.

What differs, and why:

- The world of one task holds only that customer's user record and orders (plus any
  order a gold action names). Products are read-only in tau-bench, so they live in the
  shared fixture, as does a lookup index of all users. A read of another customer's
  record returns the lookup fields only; a write to a record outside the world returns
  ``Error: ... not found``. This keeps a run's checkpoints small (kilobytes, not the
  2 MB database) without changing what a correct agent can do.
- ``calculate`` parses arithmetic itself instead of calling ``eval``.
"""

from __future__ import annotations

import ast
import copy
import gzip
import json
import operator
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from hel.core.util import canonical_json, sha256_text
from hel.replay.gateway import Tool
from hel.twin.world import World

DATA = Path(__file__).parent / "data"
LATENCY_MS = 50.0  # simulated service latency per call

WRITES = (
    "cancel_pending_order",
    "exchange_delivered_order_items",
    "modify_pending_order_address",
    "modify_pending_order_items",
    "modify_pending_order_payment",
    "modify_user_address",
    "return_delivered_order_items",
)
READS = (
    "calculate",
    "find_user_id_by_email",
    "find_user_id_by_name_zip",
    "get_order_details",
    "get_product_details",
    "get_user_details",
    "list_all_product_types",
    "think",
    "transfer_to_human_agents",
)
TOOL_NAMES = tuple(sorted(WRITES + READS))


@cache
def load(name: str) -> Any:
    """One of the vendored data files (``users``, ``orders``, ``products``, ...)."""
    if name == "tool_infos":
        return json.loads((DATA / "tool_infos.json").read_text())
    with gzip.open(DATA / f"{name}.json.gz", "rt") as handle:
        return json.load(handle)


def input_schemas() -> dict[str, dict[str, Any]]:
    """JSON schemas of the tool inputs, fixed in code (only descriptions are editable)."""
    schemas: dict[str, dict[str, Any]] = {}
    for name, info in load("tool_infos").items():
        params = copy.deepcopy(info["parameters"])
        params.setdefault("required", [])
        params["additionalProperties"] = False
        schemas[name] = params
    return schemas


def domain_sha() -> str:
    """Identity of the simulated service: tool schemas and this module's semantics."""
    return sha256_text(canonical_json(input_schemas()) + "tau-retail-domain-v1")


def catalog() -> dict[str, Any]:
    """The shared, read-only fixture: products and a lookup index of all users."""
    users = load("users")
    return {
        "products": load("products"),
        "user_index": {
            uid: {
                "email": u["email"],
                "first_name": u["name"]["first_name"],
                "last_name": u["name"]["last_name"],
                "zip": u["address"]["zip"],
            }
            for uid, u in sorted(users.items())
        },
    }


def initial_state(user_id: str, extra_orders: list[str]) -> dict[str, dict[str, dict[str, Any]]]:
    """The world of one task: the customer and their orders."""
    users, orders = load("users"), load("orders")
    order_ids = sorted(set(users[user_id]["orders"]) | set(extra_orders))
    return {
        "users": {user_id: copy.deepcopy(users[user_id])},
        "orders": {oid: copy.deepcopy(orders[oid]) for oid in order_ids if oid in orders},
    }


# ------------------------------------------------------------------ calculate

_OPS: dict[type, Callable[..., float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _arith(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _arith(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_arith(node.left), _arith(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_arith(node.operand))
    raise ValueError("unsupported expression")


def calculate(expression: str) -> str:
    if not all(char in "0123456789+-*/(). " for char in expression):
        return "Error: invalid characters in expression"
    try:
        return str(round(_arith(ast.parse(expression, mode="eval")), 2))
    except (SyntaxError, ValueError, ZeroDivisionError) as exc:
        return f"Error: {exc}"


# ------------------------------------------------------------------ tools


def make_tools(world: World, fixture: dict[str, Any]) -> dict[str, Tool]:
    products: dict[str, Any] = fixture["products"]
    index: dict[str, dict[str, str]] = fixture["user_index"]

    def text(value: str) -> dict[str, Any]:
        return {"output": {"text": value}, "latency_ms": LATENCY_MS, "cost_units": 0.0}

    def s(args: dict[str, Any], key: str) -> str:
        return str(args.get(key, ""))

    def ids(args: dict[str, Any], key: str) -> list[str]:
        value = args.get(key, [])
        return [str(v) for v in value] if isinstance(value, list) else []

    def order(oid: str) -> dict[str, Any] | None:
        return world.get("orders", oid)

    def user(uid: str) -> dict[str, Any] | None:
        return world.get("users", uid)

    # A write that changes nothing records no event: tau-bench scores the state only,
    # so a no-op write (an address set to what it already is) is not a change.
    def save(op: str, table: str, rid: str, record: dict[str, Any]) -> dict[str, Any]:
        if world.get(table, rid) == record:
            return record
        return world.commit(op, {"table": table, "id": rid, "set": record})

    def save_order(op: str, oid: str, record: dict[str, Any]) -> str:
        return json.dumps(save(op, "orders", oid, record))

    def save_user(op: str, uid: str, record: dict[str, Any]) -> None:
        save(op, "users", uid, record)

    def user_matches(uid: str) -> dict[str, str] | None:
        own = user(uid)
        if own is not None:  # the world's copy wins: the address may have changed
            return {
                "email": own["email"],
                "first_name": own["name"]["first_name"],
                "last_name": own["name"]["last_name"],
                "zip": own["address"]["zip"],
            }
        return index.get(uid)

    # ---------------------------------------------------------------- reads

    def find_user_id_by_email(args: dict[str, Any]) -> dict[str, Any]:
        email = s(args, "email").lower()
        for uid in index:
            row = user_matches(uid)
            if row and row["email"].lower() == email:
                return text(uid)
        return text("Error: user not found")

    def find_user_id_by_name_zip(args: dict[str, Any]) -> dict[str, Any]:
        first, last, zip_ = (
            s(args, "first_name").lower(),
            s(args, "last_name").lower(),
            s(args, "zip"),
        )
        for uid in index:
            row = user_matches(uid)
            if (
                row
                and row["first_name"].lower() == first
                and row["last_name"].lower() == last
                and row["zip"] == zip_
            ):
                return text(uid)
        return text("Error: user not found")

    def get_user_details(args: dict[str, Any]) -> dict[str, Any]:
        record = user(s(args, "user_id"))
        return text(json.dumps(record) if record is not None else "Error: user not found")

    def get_order_details(args: dict[str, Any]) -> dict[str, Any]:
        record = order(s(args, "order_id"))
        return text(json.dumps(record) if record is not None else "Error: order not found")

    def get_product_details(args: dict[str, Any]) -> dict[str, Any]:
        record = products.get(s(args, "product_id"))
        return text(json.dumps(record) if record is not None else "Error: product not found")

    def list_all_product_types(args: dict[str, Any]) -> dict[str, Any]:
        names = {p["name"]: p["product_id"] for p in products.values()}
        return text(json.dumps(dict(sorted(names.items()))))

    def calculate_tool(args: dict[str, Any]) -> dict[str, Any]:
        return text(calculate(s(args, "expression")))

    def think(args: dict[str, Any]) -> dict[str, Any]:
        return text("")

    def transfer_to_human_agents(args: dict[str, Any]) -> dict[str, Any]:
        return text("Transfer successful")

    # ---------------------------------------------------------------- writes

    def cancel_pending_order(args: dict[str, Any]) -> dict[str, Any]:
        oid, reason = s(args, "order_id"), s(args, "reason")
        record = order(oid)
        if record is None:
            return text("Error: order not found")
        if record["status"] != "pending":
            return text("Error: non-pending order cannot be cancelled")
        if reason not in ("no longer needed", "ordered by mistake"):
            return text("Error: invalid reason")
        refunds = []
        refunded_to_card = False
        owner = user(record["user_id"])
        for payment in record["payment_history"]:
            pid = payment["payment_method_id"]
            refunds.append(
                {
                    "transaction_type": "refund",
                    "amount": payment["amount"],
                    "payment_method_id": pid,
                }
            )
            if "gift_card" in pid and owner is not None:
                method = owner["payment_methods"][pid]
                method["balance"] = round(method["balance"] + payment["amount"], 2)
                refunded_to_card = True
        if owner is not None and refunded_to_card:
            save_user("cancel_pending_order", record["user_id"], owner)
        record["status"] = "cancelled"
        record["cancel_reason"] = reason
        record["payment_history"] = record["payment_history"] + refunds
        return text(save_order("cancel_pending_order", oid, record))

    def _swap_check(
        record: dict[str, Any], item_ids: list[str], new_item_ids: list[str]
    ) -> tuple[str | None, float]:
        all_ids = [item["item_id"] for item in record["items"]]
        for item_id in item_ids:
            if item_ids.count(item_id) > all_ids.count(item_id):
                return f"Error: {item_id} not found", 0.0
        if len(item_ids) != len(new_item_ids):
            return "Error: the number of items to be exchanged should match", 0.0
        diff = 0.0
        for item_id, new_id in zip(item_ids, new_item_ids, strict=True):
            item = next(i for i in record["items"] if i["item_id"] == item_id)
            variants = products[item["product_id"]]["variants"]
            if not (new_id in variants and variants[new_id]["available"]):
                return f"Error: new item {new_id} not found or available", 0.0
            diff += variants[new_id]["price"] - item["price"]
        return None, diff

    def exchange_delivered_order_items(args: dict[str, Any]) -> dict[str, Any]:
        oid, pid = s(args, "order_id"), s(args, "payment_method_id")
        item_ids, new_ids = ids(args, "item_ids"), ids(args, "new_item_ids")
        record = order(oid)
        if record is None:
            return text("Error: order not found")
        if record["status"] != "delivered":
            return text("Error: non-delivered order cannot be exchanged")
        error, diff = _swap_check(record, item_ids, new_ids)
        if error:
            return text(error)
        diff = round(diff, 2)
        owner = user(record["user_id"])
        if owner is None or pid not in owner["payment_methods"]:
            return text("Error: payment method not found")
        method = owner["payment_methods"][pid]
        if method["source"] == "gift_card" and method["balance"] < diff:
            return text("Error: insufficient gift card balance to pay for the price difference")
        record["status"] = "exchange requested"
        record["exchange_items"] = sorted(item_ids)
        record["exchange_new_items"] = sorted(new_ids)
        record["exchange_payment_method_id"] = pid
        record["exchange_price_difference"] = diff
        return text(save_order("exchange_delivered_order_items", oid, record))

    def modify_pending_order_items(args: dict[str, Any]) -> dict[str, Any]:
        oid, pid = s(args, "order_id"), s(args, "payment_method_id")
        item_ids, new_ids = ids(args, "item_ids"), ids(args, "new_item_ids")
        record = order(oid)
        if record is None:
            return text("Error: order not found")
        if record["status"] != "pending":
            return text("Error: non-pending order cannot be modified")
        error, diff = _swap_check(record, item_ids, new_ids)
        if error:
            return text(error)
        owner = user(record["user_id"])
        if owner is None or pid not in owner["payment_methods"]:
            return text("Error: payment method not found")
        method = owner["payment_methods"][pid]
        if method["source"] == "gift_card" and method["balance"] < diff:
            return text("Error: insufficient gift card balance to pay for the new item")
        record["payment_history"] = record["payment_history"] + [
            {
                "transaction_type": "payment" if diff > 0 else "refund",
                "amount": abs(diff),
                "payment_method_id": pid,
            }
        ]
        if method["source"] == "gift_card":
            method["balance"] = round(method["balance"] - diff, 2)
            save_user("modify_pending_order_items", record["user_id"], owner)
        for item_id, new_id in zip(item_ids, new_ids, strict=True):
            item = next(i for i in record["items"] if i["item_id"] == item_id)
            variant = products[item["product_id"]]["variants"][new_id]
            item["item_id"] = new_id
            item["price"] = variant["price"]
            item["options"] = variant["options"]
        record["status"] = "pending (item modified)"
        return text(save_order("modify_pending_order_items", oid, record))

    def modify_pending_order_payment(args: dict[str, Any]) -> dict[str, Any]:
        oid, pid = s(args, "order_id"), s(args, "payment_method_id")
        record = order(oid)
        if record is None:
            return text("Error: order not found")
        if record["status"] != "pending":
            return text("Error: non-pending order cannot be modified")
        owner = user(record["user_id"])
        if owner is None or pid not in owner["payment_methods"]:
            return text("Error: payment method not found")
        history = record["payment_history"]
        if len(history) > 1 or history[0]["transaction_type"] != "payment":
            return text("Error: there should be exactly one payment for a pending order")
        old = history[0]["payment_method_id"]
        if old == pid:
            return text("Error: the new payment method should be different from the current one")
        amount = history[0]["amount"]
        method = owner["payment_methods"][pid]
        if method["source"] == "gift_card" and method["balance"] < amount:
            return text("Error: insufficient gift card balance to pay for the order")
        record["payment_history"] = history + [
            {"transaction_type": "payment", "amount": amount, "payment_method_id": pid},
            {"transaction_type": "refund", "amount": amount, "payment_method_id": old},
        ]
        changed = False
        if method["source"] == "gift_card":
            method["balance"] = round(method["balance"] - amount, 2)
            changed = True
        if "gift_card" in old:
            previous = owner["payment_methods"][old]
            previous["balance"] = round(previous["balance"] + amount, 2)
            changed = True
        if changed:
            save_user("modify_pending_order_payment", record["user_id"], owner)
        return text(save_order("modify_pending_order_payment", oid, record))

    def _address(args: dict[str, Any]) -> dict[str, str]:
        return {k: s(args, k) for k in ("address1", "address2", "city", "state", "country", "zip")}

    def modify_pending_order_address(args: dict[str, Any]) -> dict[str, Any]:
        oid = s(args, "order_id")
        record = order(oid)
        if record is None:
            return text("Error: order not found")
        if record["status"] != "pending":
            return text("Error: non-pending order cannot be modified")
        record["address"] = _address(args)
        return text(save_order("modify_pending_order_address", oid, record))

    def modify_user_address(args: dict[str, Any]) -> dict[str, Any]:
        uid = s(args, "user_id")
        record = user(uid)
        if record is None:
            return text("Error: user not found")
        record["address"] = _address(args)
        save_user("modify_user_address", uid, record)
        return text(json.dumps(user(uid)))

    def return_delivered_order_items(args: dict[str, Any]) -> dict[str, Any]:
        oid, pid, item_ids = (
            s(args, "order_id"),
            s(args, "payment_method_id"),
            ids(args, "item_ids"),
        )
        record = order(oid)
        if record is None:
            return text("Error: order not found")
        if record["status"] != "delivered":
            return text("Error: non-delivered order cannot be returned")
        owner = user(record["user_id"])
        if owner is None or pid not in owner["payment_methods"]:
            return text("Error: payment method not found")
        if "gift_card" not in pid and pid != record["payment_history"][0]["payment_method_id"]:
            return text(
                "Error: payment method should be either the original payment method or a gift card"
            )
        all_ids = [item["item_id"] for item in record["items"]]
        for item_id in item_ids:
            if item_ids.count(item_id) > all_ids.count(item_id):
                return text("Error: some item not found")
        record["status"] = "return requested"
        record["return_items"] = sorted(item_ids)
        record["return_payment_method_id"] = pid
        return text(save_order("return_delivered_order_items", oid, record))

    fns: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "calculate": calculate_tool,
        "cancel_pending_order": cancel_pending_order,
        "exchange_delivered_order_items": exchange_delivered_order_items,
        "find_user_id_by_email": find_user_id_by_email,
        "find_user_id_by_name_zip": find_user_id_by_name_zip,
        "get_order_details": get_order_details,
        "get_product_details": get_product_details,
        "get_user_details": get_user_details,
        "list_all_product_types": list_all_product_types,
        "modify_pending_order_address": modify_pending_order_address,
        "modify_pending_order_items": modify_pending_order_items,
        "modify_pending_order_payment": modify_pending_order_payment,
        "modify_user_address": modify_user_address,
        "return_delivered_order_items": return_delivered_order_items,
        "think": think,
        "transfer_to_human_agents": transfer_to_human_agents,
    }
    return {name: Tool(name, fn, writes=name in WRITES) for name, fn in fns.items()}
