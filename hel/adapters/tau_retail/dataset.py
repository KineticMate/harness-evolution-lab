"""Build ``tau-retail-v1`` from the tau-bench retail tasks.

Each tau-bench task is a customer brief (``instruction``), the customer's user id and
the gold actions an ideal agent takes. Here a task's world is that customer's records;
its expected state is what the gold actions leave behind, computed by running them on
the same tools the agent gets; and its checks compare the agent's final state with it:

* ``record_equals`` for every record the gold actions change,
* ``only_changed`` so that no other record is written,
* ``writes_at_most(0)`` when the gold actions change nothing,
* ``reply_contains`` for each value tau-bench expects the agent to tell the customer.

This is tau-bench's reward (the database hash after the run, plus required outputs)
expressed as named checks, so a failed task says which record or value was wrong.

The agent gets the whole brief in one message: there is no simulated user to ask
follow-up questions or to confirm actions (``docs/adr/0013``).

Splits: a family is one customer (``user_id``), and a family never spans splits.
SELECTION and SEALED split the 115 tau-bench test tasks by customer, unchanged. DEV
takes one task from each of the first 60 train customers, in a fixed hash order, who
do not appear in the test set, skipping train tasks whose gold writes fail.
"""

from __future__ import annotations

from typing import Any

from hel.adapters.tau_retail.domain import WRITES, catalog, initial_state, load, make_tools
from hel.core.util import sha256_text
from hel.twin.world import World

DATASET_ID = "tau-retail-v1"
DATASET_VERSION = "2026-12-08"
DEV_TASKS = 60

KIND = {
    "cancel_pending_order": "cancel",
    "modify_pending_order_address": "modify",
    "modify_pending_order_items": "modify",
    "modify_pending_order_payment": "modify",
    "modify_user_address": "modify",
    "return_delivered_order_items": "return",
    "exchange_delivered_order_items": "exchange",
}


def category(actions: list[dict[str, Any]]) -> str:
    kinds = {KIND[a["name"]] for a in actions if a["name"] in KIND}
    if not kinds:
        return "no_write"
    return kinds.pop() if len(kinds) == 1 else "mixed"


def gold(
    user_id: str, actions: list[dict[str, Any]], fixture: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], int]:
    """Initial world, the state after the gold actions, and how many gold writes fail.

    A few tau-bench gold actions return an error (an insufficient gift card balance, a
    payment method the policy does not allow). As in tau-bench, such an action changes
    nothing, and the expected state is what the others leave behind.
    """
    extra = [str(a["kwargs"]["order_id"]) for a in actions if "order_id" in a["kwargs"]]
    state = initial_state(user_id, extra)
    world = World(state)
    tools = make_tools(world, fixture)
    failed = 0
    for action in actions:
        output = tools[action["name"]].fn(dict(action["kwargs"]))["output"]["text"]
        failed += action["name"] in WRITES and output.startswith("Error")
    return state, world.snapshot(), failed


def checks(
    initial: dict[str, Any], final: dict[str, Any], outputs: list[str]
) -> list[dict[str, Any]]:
    changed = [
        (table, rid)
        for table in sorted(final)
        for rid in sorted(final[table])
        if initial.get(table, {}).get(rid) != final[table][rid]
    ]
    rows: list[dict[str, Any]] = [
        {"check": "record_equals", "args": {"table": t, "id": r, "value": final[t][r]}}
        for t, r in changed
    ]
    if changed:
        rows.append({"check": "only_changed", "args": {"records": [[t, r] for t, r in changed]}})
    else:
        rows.append({"check": "writes_at_most", "args": {"n": 0}})
    rows += [{"check": "reply_contains", "args": {"text": str(o)}} for o in outputs]
    return rows


def _row(
    task_id: str, split: str, raw: dict[str, Any], fixture: dict[str, Any], seed: int
) -> dict[str, Any]:
    initial, final, _ = gold(raw["user_id"], raw["actions"], fixture)
    return {
        "id": task_id,
        "family_id": raw["user_id"],
        "category": category(raw["actions"]),
        "split": split,
        "dataset_version": DATASET_VERSION,
        "query": raw["instruction"],
        "world": {"seed": seed, "state": initial, "perturbations": []},
        "checks": checks(initial, final, raw.get("outputs") or []),
    }


def _order(user_id: str) -> str:
    return sha256_text(f"tau-retail-v1|{user_id}")


def build() -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    fixture = catalog()
    test, train = load("tasks_test"), load("tasks_train")
    test_users = sorted({t["user_id"] for t in test}, key=_order)
    to_split = {u: ("selection", "sealed")[i % 2] for i, u in enumerate(test_users)}
    splits: dict[str, list[dict[str, Any]]] = {"dev": [], "selection": [], "sealed": []}
    for i, raw in enumerate(test):
        split = to_split[raw["user_id"]]
        splits[split].append(_row(f"tau-test-{i:03d}", split, raw, fixture, i))

    first: dict[str, int] = {}
    for i, raw in enumerate(train):
        # DEV is what a proposer learns from: skip train tasks whose gold writes fail.
        if raw["user_id"] not in to_split and not gold(raw["user_id"], raw["actions"], fixture)[2]:
            first.setdefault(raw["user_id"], i)
    for user_id in sorted(first, key=_order)[:DEV_TASKS]:
        i = first[user_id]
        splits["dev"].append(_row(f"tau-train-{i:03d}", "dev", train[i], fixture, 1000 + i))
    splits["dev"].sort(key=lambda r: r["id"])
    return fixture, splits
