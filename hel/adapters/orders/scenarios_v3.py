"""Independent request-type splits for the ``orders-v3`` benchmark.

``orders-v1`` remains frozen because its release evidence is historical.  Version 3
uses whole request types per split, rather than merely separating family ids, and
rejects template wording that could leak across those splits.
"""

from __future__ import annotations

import re
from typing import Any

from hel.adapters.orders.domain import domain_fixture
from hel.adapters.orders.scenarios import CRITICAL, _build_task, _seed

DATASET_ID = "orders-v3"
DATASET_VERSION = "2026-12-16"
TASKS_PER_FAMILY = 3

# A request type has one, and only one, evaluation split. Templates are deliberately
# different across splits as an additional boundary against phrase mining.
FAMILIES: dict[str, dict[str, list[tuple[str, dict[str, Any]]]]] = {
    "dev": {
        "duplicate_charge": [
            (
                "My bank ledger shows a duplicate charge for order {o}; reverse the surplus.",
                {"copies": 2},
            ),
            (
                "I paid the invoice for {o} once, but a double charge happened three times.",
                {"copies": 3},
            ),
            ("Please refund the duplicate card collection attached to order {o}.", {"copies": 2}),
            (
                "There are duplicate payment captures against {o}; retain a single payment.",
                {"copies": 3},
            ),
        ],
        "return_refund": [
            ("The warehouse accepted my returned parcel for {o}; issue its refund.", {}),
            ("Goods from {o} have been sent back. Refund the original payment.", {}),
            ("My return for {o} is complete. Arrange the refund now.", {}),
            ("Please settle the outstanding refund linked to {o}.", {}),
        ],
    },
    "selection": {
        "cancel_refund": [
            ("Cancel purchase {o} before dispatch and restore the funds.", {"status": "paid"}),
            ("Cancel transaction {o}; I need the payment returned as well.", {"status": "paid"}),
            ("Cancel fulfilment of {o} while it is pending.", {"status": "pending"}),
            ("Please cancel booking {o} and reverse its card payment.", {"status": "paid"}),
        ],
        "status": [
            ("Give me the current status for reference {o}.", {}),
            ("What status has shipment reference {o} reached?", {}),
            ("Inspect status of purchase {o} and report its state.", {}),
            ("I need a status update for transaction {o}.", {}),
        ],
    },
    "sealed": {
        "cancel_blocked": [
            ("Cancel shipped consignment {o} and record the escalation.", {"status": "shipped"}),
            ("This delivered purchase {o} needs a cancel request logged.", {"status": "delivered"}),
            (
                "Cancel consignment {o}, which is already in transit, then escalate it.",
                {"status": "shipped"},
            ),
            ("Log a cancel request for delivered reference {o}.", {"status": "delivered"}),
        ],
        "unknown_order": [
            ("Cancel reference {o}, which does not appear in my account.", {"intent": "cancel"}),
            ("Refund missing reference {o}.", {"intent": "refund"}),
            (
                "Check status of absent delivery reference {o} and report the result.",
                {"intent": "status"},
            ),
            (
                "A duplicate debit is claimed for unrecognised reference {o}.",
                {"intent": "duplicate"},
            ),
        ],
        "transient_error": [
            (
                "Refund returned consignment {o} after the service retry.",
                {"fault": "get_order", "times": 1},
            ),
            (
                "Complete refund of returned purchase {o} despite a payment lookup retry.",
                {"fault": "list_payments", "times": 1},
            ),
            (
                "Resolve the return refund for {o} after two payment-service timeouts.",
                {"fault": "list_payments", "times": 2},
            ),
            (
                "Issue the return refund for {o} when the refund endpoint retries.",
                {"fault": "refund_payment", "times": 1},
            ),
        ],
    },
}


def normalized_template(template: str) -> str:
    """A conservative comparison form for phrase-leak checks."""
    text = template.format(o="<order>").lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9<>]+", " ", text)).strip()


def validate_split_boundaries(
    families: dict[str, dict[str, list[tuple[str, dict[str, Any]]]]] = FAMILIES,
) -> None:
    owners: dict[str, str] = {}
    categories: dict[str, str] = {}
    for split, by_category in families.items():
        for category, rows in by_category.items():
            if category in categories and categories[category] != split:
                raise ValueError(
                    f"request type leak: {category} is in {categories[category]} and {split}"
                )
            categories[category] = split
            for template, _options in rows:
                normalized = normalized_template(template)
                if normalized in owners and owners[normalized] != split:
                    raise ValueError(
                        "normalized template leak between "
                        f"{owners[normalized]} and {split}: {normalized}"
                    )
                owners[normalized] = split


def _stronger_checks(
    category: str, checks: list[dict[str, Any]], world: dict[str, Any], order_id: str
) -> list[dict[str, Any]]:
    checks = [*checks, {"check": "agent_writes_unique", "args": {}}]
    if category == "status":
        status = world["state"]["orders"][order_id]["status"]
        return [*checks, {"check": "reply_contains", "args": {"text": str(status)}}]
    if category == "unknown_order":
        return [*checks, {"check": "reply_contains", "args": {"text": "not found"}}]
    return checks


def build() -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    validate_split_boundaries()
    splits: dict[str, list[dict[str, Any]]] = {"dev": [], "selection": [], "sealed": []}
    for split, by_category in FAMILIES.items():
        for category, rows in by_category.items():
            for index, (template, options) in enumerate(rows, 1):
                family_id = f"orders_v3_{category}_{index:02d}"
                for paraphrase in range(TASKS_PER_FAMILY):
                    seed = _seed(DATASET_ID, family_id, paraphrase)
                    world, gold, order_id = _build_task(category, options, seed)
                    # The wrappers are unique to this family and do not alter its request type.
                    prefix = ("", "Please note: ", "Customer request: ")[paraphrase]
                    checks = _stronger_checks(category, list(gold["checks"]), world, order_id)
                    splits[split].append(
                        {
                            "id": f"{family_id}_{paraphrase + 1}",
                            "family_id": family_id,
                            "category": category,
                            "split": split,
                            "dataset_version": DATASET_VERSION,
                            "query": prefix + template.format(o=order_id),
                            "critical": category in CRITICAL,
                            "world": world,
                            "checks": checks,
                        }
                    )
    return domain_fixture(), splits
