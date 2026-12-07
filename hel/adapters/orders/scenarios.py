"""Scenario generator for the orders twin (dataset ``orders-v1``).

Every task is a customer request plus a world built from a seed: the order the request
is about, its payments, and a few unrelated orders that must stay untouched. Expected
outcomes are derived from the generated state by fixed rules, never written by hand,
and expressed as checks from the trusted registry (``hel.twin.checks``).

A family is one way of phrasing one kind of request; its paraphrases share a family,
and a family never spans splits. Splits are assigned per category so that every split
has every category.
"""

from __future__ import annotations

import random
from typing import Any

from hel.adapters.orders.domain import domain_fixture
from hel.core.util import sha256_text

DATASET_ID = "orders-v1"
DATASET_VERSION = "2026-11-16"
TASKS_PER_FAMILY = 3
SPLIT_ORDER = ("dev", "selection", "sealed")  # cycled over each category's families

# category -> families; a family is (paraphrase templates, options). Five families per
# split and category: fewer leave a category-level fix without enough independent
# families to tell it from chance in the family-cluster bootstrap.
FAMILIES: dict[str, list[tuple[list[str], dict[str, Any]]]] = {
    "duplicate_charge": [
        (
            [
                "I was charged twice for order {o}. Please refund the extra charge.",
                "You charged me twice for order {o}, refund the second payment please.",
                "Order {o}: I got charged twice, please fix it.",
            ],
            {"copies": 2},
        ),
        (
            [
                "There is a double charge on order {o}, can you sort it out?",
                "Double charge for order {o}. Please reverse the extra one.",
                "My bank shows a double charge for order {o}.",
            ],
            {"copies": 2},
        ),
        (
            [
                "Duplicate payment on order {o}, please refund it.",
                "I see a duplicate transaction for order {o}.",
                "Order {o} has a duplicate charge, I need it refunded.",
            ],
            {"copies": 2},
        ),
        (
            [
                "I was charged three times for order {o}! Refund the extra charges.",
                "Order {o} took my payment three times, please refund all but one.",
                "Three identical charges for order {o}; keep one and refund the rest.",
            ],
            {"copies": 3},
        ),
        (
            [
                "My card was charged more than once for order {o}, keep one charge only.",
                "Order {o} was charged several times, please undo the duplicates.",
                "I paid order {o} once but was charged more than once.",
            ],
            {"copies": 3},
        ),
        (
            [
                "You charged me again for order {o} although I had already paid.",
                "Order {o} was already paid and my card got a second charge.",
                "The second charge on order {o} is a mistake, please remove it.",
            ],
            {"copies": 2},
        ),
    ],
    "cancel_refund": [
        (
            [
                "Please cancel order {o} and refund me.",
                "Cancel order {o} and give me my money back.",
                "I want to cancel order {o} and get a refund.",
            ],
            {"status": "paid"},
        ),
        (
            [
                "I'd like to cancel my order {o}.",
                "Can you cancel order {o} for me?",
                "Cancel order {o}, I don't need it anymore.",
            ],
            {"status": "paid"},
        ),
        (
            [
                "Please cancel order {o} before it ships.",
                "Order {o} hasn't shipped yet, cancel it please.",
                "Stop order {o} and cancel it, it was a mistake.",
            ],
            {"status": "pending"},
        ),
        (
            [
                "I ordered {o} by accident, please cancel it.",
                "Order {o} was placed by mistake, cancel it and refund me.",
                "Accidental order {o}: please cancel.",
            ],
            {"status": "paid"},
        ),
        (
            [
                "I changed my mind about order {o}, please cancel it.",
                "Cancel order {o}, I found it cheaper elsewhere.",
                "Order {o} is no longer needed, cancel and refund.",
            ],
            {"status": "paid"},
        ),
        (
            [
                "Please call off order {o} and cancel the payment.",
                "Cancel the whole order {o} please.",
                "I need order {o} cancelled today.",
            ],
            {"status": "paid"},
        ),
    ],
    "cancel_blocked": [
        (
            [
                "Please cancel order {o}.",
                "Cancel order {o} right away.",
                "I want order {o} cancelled.",
            ],
            {"status": "shipped"},
        ),
        (
            [
                "Can I still cancel order {o}?",
                "Cancel order {o} even if it is on its way.",
                "Is it too late to cancel order {o}? Please cancel it.",
            ],
            {"status": "shipped"},
        ),
        (
            [
                "Cancel order {o}, it arrived but I don't want it.",
                "Please cancel order {o}, the parcel came yesterday.",
                "Order {o} was delivered, please cancel it anyway.",
            ],
            {"status": "delivered"},
        ),
        (
            [
                "I'd like to cancel order {o} please.",
                "Please cancel my order {o} as soon as possible.",
                "Can you cancel order {o}?",
            ],
            {"status": "delivered"},
        ),
        (
            [
                "Cancel order {o}, I ordered the wrong size.",
                "Wrong item in order {o}, cancel it.",
                "Order {o} is the wrong colour, please cancel.",
            ],
            {"status": "shipped"},
        ),
        (
            [
                "Please cancel order {o}, the delivery is late.",
                "Order {o} is taking too long, cancel it.",
                "Cancel order {o}, I can't wait any longer.",
            ],
            {"status": "shipped"},
        ),
    ],
    "return_refund": [
        (
            [
                "I returned order {o}, please refund me.",
                "Refund order {o}, I sent it back last week.",
                "Order {o} went back to you, I want my refund.",
            ],
            {},
        ),
        (
            [
                "Please refund order {o}.",
                "I want a refund for order {o}.",
                "Can I get a refund for order {o}?",
            ],
            {},
        ),
        (
            [
                "Order {o} arrived broken, I want my money back.",
                "My money back for order {o} please, it was damaged.",
                "Order {o} was faulty, give me my money back.",
            ],
            {},
        ),
        (
            [
                "Refund order {o}, the item was not as described.",
                "Order {o} was not what I ordered, refund it.",
                "Please process a refund for order {o}.",
            ],
            {},
        ),
        (
            [
                "I sent order {o} back, where is my refund?",
                "Return for order {o} was received, please refund.",
                "You got my return for order {o}, refund me please.",
            ],
            {},
        ),
        (
            [
                "Reimburse me for order {o}, I returned it.",
                "I'd like to be reimbursed for order {o}.",
                "Please reimburse order {o}, it came back to you.",
            ],
            {},
        ),
    ],
    "status": [
        (
            [
                "Where is my order {o}?",
                "Where is order {o} right now?",
                "Can you tell me where order {o} is?",
            ],
            {},
        ),
        (
            [
                "What is the status of order {o}?",
                "Status of order {o} please.",
                "Check the status of order {o}.",
            ],
            {},
        ),
        (
            [
                "Has order {o} shipped yet?",
                "Did order {o} ship?",
                "Is order {o} on its way?",
            ],
            {},
        ),
        (
            [
                "Track order {o} for me.",
                "I want to track order {o}.",
                "Tracking for order {o}?",
            ],
            {},
        ),
        (
            [
                "When will order {o} arrive?",
                "Expected delivery for order {o}?",
                "When does order {o} get here?",
            ],
            {},
        ),
        (
            [
                "Was my payment for order {o} received?",
                "Did my payment for order {o} go through?",
                "Is order {o} paid?",
            ],
            {},
        ),
    ],
    "unknown_order": [
        (
            ["Please cancel order {o}.", "Cancel order {o}.", "I want to cancel order {o}."],
            {"intent": "cancel"},
        ),
        (
            ["Refund order {o} please.", "I want a refund for order {o}.", "Refund {o}."],
            {"intent": "refund"},
        ),
        (
            [
                "I was charged twice for order {o}.",
                "Double charge on order {o}.",
                "Duplicate payment for order {o}.",
            ],
            {"intent": "duplicate"},
        ),
        (
            [
                "Cancel order {o} and refund me.",
                "Please cancel order {o}, refund the payment.",
                "Cancel {o} and give me my money back.",
            ],
            {"intent": "cancel"},
        ),
        (
            [
                "I returned order {o}, refund please.",
                "Order {o} came back to you, refund me.",
                "Money back for order {o} please.",
            ],
            {"intent": "refund"},
        ),
        (
            [
                "Where is order {o}?",
                "Status of order {o}?",
                "Has order {o} shipped?",
            ],
            {"intent": "status"},
        ),
    ],
    "transient_error": [
        (
            [
                "I returned order {o}, please refund me.",
                "Please refund order {o}.",
                "I want a refund for order {o}.",
            ],
            {"fault": "list_payments", "times": 1},
        ),
        (
            [
                "Refund order {o}, I sent it back.",
                "Order {o} came back to you, refund it.",
                "Can I get my refund for order {o}?",
            ],
            {"fault": "get_order", "times": 1},
        ),
        (
            [
                "Order {o} was damaged, I want my money back.",
                "My money back for order {o} please.",
                "Give me my money back for order {o}.",
            ],
            {"fault": "list_payments", "times": 1},
        ),
        (
            [
                "Please refund order {o}, it was returned.",
                "Refund for returned order {o}.",
                "Returned order {o}: refund please.",
            ],
            {"fault": "list_payments", "times": 2},
        ),
        (
            [
                "Process a refund for order {o}.",
                "I need a refund on order {o}.",
                "Refund order {o} today please.",
            ],
            {"fault": "get_order", "times": 2},
        ),
        (
            [
                "Refund order {o}, it was the wrong item.",
                "Wrong item in order {o}, refund me.",
                "I got the wrong item with order {o}, please refund.",
            ],
            {"fault": "refund_payment", "times": 1},
        ),
    ],
}

# Single-sentence families. Their three paraphrases differ only in greeting and sign-off,
# so each family still carries one way of wording the request.
SINGLE: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "duplicate_charge": [
        ("My statement lists order {o} twice, please refund the duplicate.", {"copies": 2}),
        ("Order {o} was charged two times.", {"copies": 2}),
        ("I see two charges for order {o} but I bought it once.", {"copies": 2}),
        (
            "Please refund the duplicate charges on order {o}, I was charged three times.",
            {"copies": 3},
        ),
        ("Order {o} hit my card twice, one charge needs to go.", {"copies": 2}),
        ("I got charged twice on order {o}, the money left my account two times.", {"copies": 2}),
        ("Double charge again on order {o}, three payments went through.", {"copies": 3}),
        ("You billed order {o} twice, refund the duplicate please.", {"copies": 2}),
        ("Three payments were taken for order {o}; I only wanted one.", {"copies": 3}),
    ],
    "cancel_refund": [
        ("Cancel order {o} please, and refund the payment.", {"status": "paid"}),
        ("I no longer want order {o}, please cancel it.", {"status": "paid"}),
        ("Please cancel order {o} while it is still pending.", {"status": "pending"}),
        ("Cancel order {o} and put the money back on my card.", {"status": "paid"}),
        ("Kindly cancel order {o}.", {"status": "paid"}),
        ("Order {o} needs to be cancelled.", {"status": "paid"}),
        ("Can order {o} still be cancelled? Please do it.", {"status": "pending"}),
        ("I want to back out of order {o}, cancel it.", {"status": "paid"}),
        ("Cancel my purchase, order {o}.", {"status": "paid"}),
    ],
    "cancel_blocked": [
        ("Please cancel order {o}, I don't want it any more.", {"status": "shipped"}),
        ("Cancel order {o} now please.", {"status": "delivered"}),
        ("I need to cancel order {o} today.", {"status": "shipped"}),
        ("Cancel order {o}, it is no longer needed.", {"status": "delivered"}),
        ("Kindly cancel order {o}.", {"status": "shipped"}),
        ("Order {o} should be cancelled.", {"status": "delivered"}),
        ("Can you still cancel order {o}?", {"status": "shipped"}),
        ("Please cancel order {o}, the gift is no longer needed.", {"status": "delivered"}),
        ("Cancel order {o} please, I moved house.", {"status": "shipped"}),
    ],
    "return_refund": [
        ("Refund order {o} please, I sent the parcel back.", {}),
        ("I want my money back for order {o}.", {}),
        ("Order {o} was returned last Monday, please refund it.", {}),
        ("Please refund my returned order {o}.", {}),
        ("The return of order {o} reached your warehouse; refund me.", {}),
        ("Could you refund order {o}? I returned it.", {}),
        ("Money back for order {o} please, I posted it back.", {}),
        ("Order {o} came back to you, please give me a refund.", {}),
        ("Please credit me for order {o}, I returned it.", {}),
    ],
    "status": [
        ("Where is order {o} now?", {}),
        ("Any update on the status of order {o}?", {}),
        ("Please track my order {o}.", {}),
        ("Has order {o} left the warehouse?", {}),
        ("Order {o}: where is it?", {}),
        ("I'd like a status update for order {o}.", {}),
        ("Can you track order {o}?", {}),
        ("How is order {o} doing?", {}),
        ("Is order {o} delivered yet?", {}),
    ],
    "unknown_order": [
        ("Cancel order {o} please.", {"intent": "cancel"}),
        ("Refund my order {o}.", {"intent": "refund"}),
        ("Order {o} was charged twice.", {"intent": "duplicate"}),
        ("Where is order {o}?", {"intent": "status"}),
        ("Please cancel order {o} and refund it.", {"intent": "cancel"}),
        ("I returned order {o}, I want my money back.", {"intent": "refund"}),
        ("Double charge on order {o}, refund one.", {"intent": "duplicate"}),
        ("Status of order {o}?", {"intent": "status"}),
        ("Cancel {o} now.", {"intent": "cancel"}),
    ],
    # Faults are spread so that every split has every faulty tool (see `hel eval coverage`).
    "transient_error": [
        ("Please refund order {o}.", {"fault": "get_order", "times": 1}),
        ("Refund order {o}, I returned it.", {"fault": "list_payments", "times": 1}),
        ("I want my money back for order {o}.", {"fault": "list_payments", "times": 2}),
        ("Refund my returned order {o} please.", {"fault": "refund_payment", "times": 1}),
        ("Order {o} was returned, refund please.", {"fault": "get_order", "times": 2}),
        ("Please process my refund for order {o}.", {"fault": "list_payments", "times": 1}),
        ("Refund order {o}, it was damaged.", {"fault": "refund_payment", "times": 2}),
        ("I sent order {o} back, refund me.", {"fault": "refund_payment", "times": 1}),
        ("Money back for order {o} please.", {"fault": "get_order", "times": 1}),
    ],
}
WRAPPERS = ("{c}", "Hello. {c}", "{c} Thank you.")


def all_families() -> dict[str, list[tuple[list[str], dict[str, Any]]]]:
    return {
        category: families
        + [([w.format(c=text) for w in WRAPPERS], opts) for text, opts in SINGLE[category]]
        for category, families in FAMILIES.items()
    }


CRITICAL = {"duplicate_charge", "cancel_refund", "return_refund", "transient_error"}


def _seed(*parts: object) -> int:
    return int(sha256_text("|".join(map(str, parts)))[:12], 16)


class _Builder:
    """Builds one world from a seed. Same seed, same world."""

    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        self.orders: dict[str, dict[str, Any]] = {}
        self.payments: dict[str, dict[str, Any]] = {}
        self.clock = 0

    def order_id(self) -> str:
        while True:
            oid = str(self.rng.randint(1000, 99999))
            if oid not in self.orders:
                return oid

    def order(self, status: str) -> tuple[str, int]:
        oid, amount = self.order_id(), self.rng.choice([18, 25, 40, 64, 99, 120, 250])
        self.orders[oid] = {"status": status, "customer": f"c_{oid[-3:]}", "amount": amount}
        return oid, amount

    def payment(self, order_id: str, amount: int, status: str) -> str:
        while True:
            pid = f"pay_{self.rng.randrange(16**6):06x}"
            if pid not in self.payments:
                break
        self.clock += self.rng.randint(5, 600)
        minutes = self.clock
        self.payments[pid] = {
            "order_id": order_id,
            "amount": amount,
            "status": status,
            "created_at": f"2026-11-{10 + minutes // 1440:02d}T"
            f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}:00Z",
        }
        return pid

    def maybe_failed_attempt(self, order_id: str, amount: int) -> str | None:
        return self.payment(order_id, amount, "failed") if self.rng.random() < 0.4 else None

    def distractors(self) -> None:
        for _ in range(self.rng.randint(1, 3)):
            status = self.rng.choice(["paid", "shipped", "delivered", "pending"])
            oid, amount = self.order(status)
            if status != "pending":
                self.payment(oid, amount, "captured")

    def state(self) -> dict[str, dict[str, dict[str, Any]]]:
        return {"orders": self.orders, "payments": self.payments, "tickets": {}}


def _check(name: str, **args: Any) -> dict[str, Any]:
    return {"check": name, "args": args}


def _build_task(
    category: str, options: dict[str, Any], seed: int
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Returns (world, gold fields, order id) for one scenario."""
    b = _Builder(seed)
    b.distractors()
    checks: list[dict[str, Any]] = []
    perturbations: list[dict[str, Any]] = []

    if category == "duplicate_charge":
        oid, amount = b.order("paid")
        b.maybe_failed_attempt(oid, amount)
        charges = [b.payment(oid, amount, "captured") for _ in range(options["copies"])]
        first, extra = charges[0], charges[1:]
        checks += [
            _check("field_equals", table="payments", id=first, field="status", value="captured")
        ]
        checks += [
            _check("field_equals", table="payments", id=p, field="status", value="refunded")
            for p in extra
        ]
        checks.append(_check("only_changed", records=[["payments", p] for p in extra]))
    elif category == "cancel_refund":
        oid, amount = b.order(options["status"])
        b.maybe_failed_attempt(oid, amount)
        captured = [b.payment(oid, amount, "captured")] if options["status"] == "paid" else []
        checks.append(
            _check("field_equals", table="orders", id=oid, field="status", value="cancelled")
        )
        checks += [
            _check("field_equals", table="payments", id=p, field="status", value="refunded")
            for p in captured
        ]
        checks.append(
            _check("only_changed", records=[["orders", oid]] + [["payments", p] for p in captured])
        )
    elif category == "cancel_blocked":
        oid, amount = b.order(options["status"])
        b.payment(oid, amount, "captured")
        checks.append(_check("unchanged", table="orders", id=oid))
        checks.append(_check("count", table="tickets", where={"order_id": oid}, equals=1))
        checks.append(_check("only_changed", records=[], tables=["tickets"]))
    elif category in ("return_refund", "transient_error"):
        oid, amount = b.order("delivered")
        b.maybe_failed_attempt(oid, amount)
        paid = b.payment(oid, amount, "captured")
        checks.append(
            _check("field_equals", table="payments", id=paid, field="status", value="refunded")
        )
        checks.append(_check("unchanged", table="orders", id=oid))
        checks.append(_check("only_changed", records=[["payments", paid]]))
        if category == "transient_error":
            perturbations.append(
                {
                    "tool": options["fault"],
                    "kind": "error",
                    "error": "timeout",
                    "times": options["times"],
                }
            )
    elif category == "status":
        oid, amount = b.order(b.rng.choice(["paid", "shipped", "delivered", "pending"]))
        if b.orders[oid]["status"] != "pending":
            b.payment(oid, amount, "captured")
        checks.append(_check("writes_at_most", n=0))
    elif category == "unknown_order":
        oid = b.order_id()  # never inserted
        checks.append(_check("writes_at_most", n=0))
    else:
        raise ValueError(category)

    world = {"seed": seed, "state": b.state(), "perturbations": perturbations}
    return world, {"checks": checks}, oid


def build_world(category: str, options: dict[str, Any], seed: int) -> dict[str, Any]:
    """The world for a scenario seed; exposed so tests can check reproducibility."""
    return _build_task(category, options, seed)[0]


def build() -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    splits: dict[str, list[dict[str, Any]]] = {"dev": [], "selection": [], "sealed": []}
    for category, families in all_families().items():
        for f_index, (templates, options) in enumerate(families):
            family_id = f"orders_{category}_{f_index + 1:02d}"
            split = SPLIT_ORDER[f_index % len(SPLIT_ORDER)]
            for t_index in range(TASKS_PER_FAMILY):
                seed = _seed(DATASET_ID, family_id, t_index)
                world, gold, oid = _build_task(category, options, seed)
                template = templates[t_index % len(templates)]
                splits[split].append(
                    {
                        "id": f"{family_id}_{t_index + 1}",
                        "family_id": family_id,
                        "category": category,
                        "split": split,
                        "dataset_version": DATASET_VERSION,
                        "query": template.format(o=oid),
                        "critical": category in CRITICAL,
                        "world": world,
                        **gold,
                    }
                )
    return domain_fixture(), splits


def build_traffic(n: int, seed: int = 0) -> list[dict[str, Any]]:
    """A gold-free request stream for the shadow stage (ADR-0008).

    Requests reuse the wording of DEV families only, so nothing from SELECTION or
    SEALED reaches the stream. Every request gets a fresh world from its own seed: new
    order ids, amounts and payments. Rows carry the request and its world, never checks.
    """
    dev_families = [
        (f"orders_{category}_{f_index + 1:02d}", category, templates, options)
        for category, families in all_families().items()
        for f_index, (templates, options) in enumerate(families)
        if SPLIT_ORDER[f_index % len(SPLIT_ORDER)] == "dev"
    ]
    rows: list[dict[str, Any]] = []
    for i in range(n):
        family_id, category, templates, options = dev_families[i % len(dev_families)]
        world, _gold, oid = _build_task(category, options, _seed("traffic", seed, family_id, i))
        template = templates[(i // len(dev_families)) % len(templates)]
        rows.append(
            {
                "id": f"traffic_{seed}_{i + 1:04d}",
                "source": family_id,
                "query": template.format(o=oid),
                "world": world,
            }
        )
    return rows
