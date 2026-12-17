from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from scripts.p14b_fresh import VERSION, build

REPO = Path(__file__).resolve().parents[1]


def test_fresh_challenge_is_balanced_and_catalog_derived():
    catalog = json.loads((REPO / "datasets/search-v1/catalog.json").read_text())
    tasks = build(catalog)
    assert len(tasks) == 50
    assert len({task.id for task in tasks}) == len(tasks)
    assert len({task.family_id for task in tasks}) == 25
    assert Counter(task.category for task in tasks) == {
        "exact_product": 10,
        "multi_variant": 10,
        "broad_intent": 10,
        "vocabulary": 10,
        "negative_constraint": 10,
    }
    catalog_ids = {product["id"] for product in catalog}
    for task in tasks:
        assert task.split == "dev" and task.dataset_version == VERSION
        assert task.id.startswith("p14b.") and task.family_id.startswith("p14b/")
        assert set().union(*map(set, task.relevant_groups)) <= catalog_ids
        assert set(task.forbidden) <= catalog_ids
        assert not set(task.forbidden) & set().union(*map(set, task.relevant_groups))


def test_fresh_queries_do_not_repeat_public_dev_queries_or_ids():
    catalog = json.loads((REPO / "datasets/search-v1/catalog.json").read_text())
    fresh = build(catalog)
    dev_path = REPO / "datasets/search-v1/dev.jsonl"
    dev = [json.loads(line) for line in dev_path.read_text().splitlines()]
    assert not {task.query.casefold() for task in fresh} & {row["query"].casefold() for row in dev}
    assert not {task.id for task in fresh} & {row["id"] for row in dev}
