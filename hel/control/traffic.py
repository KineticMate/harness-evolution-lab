"""Traffic stream for the shadow stage (ADR-0008).

There is no production traffic, so the stream is built from public DEV data only:

* ``orders-v1``: DEV request wording with a fresh world per request (new order ids,
  amounts and payments), generated from its own seed.
* any other dataset: the DEV task inputs as they are, without gold labels.

SELECTION and SEALED are never read. A traffic item has no gold fields at all: the
shadow stage judges runs from signals that need no labels.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from hel.core.types import Model, TaskInput, WorldSpec
from hel.evaluation.datasets import load_dataset


class TrafficItem(Model):
    input: TaskInput
    source: str  # where the item came from: a DEV family id
    world: WorldSpec | None = None  # the simulated service the request runs against


def _orders_traffic(n: int, seed: int) -> list[TrafficItem]:
    from hel.adapters.orders.scenarios import build_traffic

    return [
        TrafficItem(
            input=TaskInput(task_id=row["id"], query=row["query"]),
            source=row["source"],
            world=WorldSpec.model_validate(row["world"]),
        )
        for row in build_traffic(n, seed)
    ]


GENERATORS: dict[str, Callable[[int, int], list[TrafficItem]]] = {
    "orders-v1": _orders_traffic,
}


def build_stream(dataset_id: str, n: int, seed: int = 0) -> list[TrafficItem]:
    """At most ``n`` requests. A dataset without a generator replays its DEV inputs,
    so it yields no more requests than DEV has tasks; ``seed`` is then unused."""
    if n < 0:
        raise ValueError("the stream size cannot be negative")
    if dataset_id in GENERATORS:
        return GENERATORS[dataset_id](n, seed)
    dev = load_dataset(dataset_id, "dev")
    return [
        TrafficItem(input=task.to_input(), source=task.family_id, world=task.world)
        for task in dev.tasks[:n]
    ]


def describe(items: list[TrafficItem], dataset_id: str, seed: int) -> dict[str, Any]:
    return {
        "dataset_id": dataset_id,
        "source": "generated from DEV wording" if dataset_id in GENERATORS else "DEV task inputs",
        "seed": seed if dataset_id in GENERATORS else None,
        "n_requests": len(items),
        "n_sources": len({i.source for i in items}),
    }
