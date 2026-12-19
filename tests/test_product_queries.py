"""Validation for the frozen Product Search external query fixture."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from hel.core.types import Task
from scripts.p14b_fresh import build as build_public_p14b_challenge

REPO = Path(__file__).resolve().parents[1]
QUERY_PATH = REPO / "docs" / "research" / "product-search" / "queries.json"
CATALOG_PATH = REPO / "datasets" / "search-v1" / "catalog.json"
DEV_PATH = REPO / "datasets" / "search-v1" / "dev.jsonl"


def _tasks() -> list[Task]:
    return [Task.model_validate(row) for row in json.loads(QUERY_PATH.read_text())]


def _signature(task: Task) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    return (
        tuple(sorted(tuple(sorted(group)) for group in task.relevant_groups)),
        tuple(sorted(task.forbidden)),
    )


def test_fixture_shape_and_catalog_references():
    tasks = _tasks()
    products = {row["id"] for row in json.loads(CATALOG_PATH.read_text())}

    assert len(tasks) == len({task.id for task in tasks}) == 60
    assert len({task.family_id for task in tasks}) == 30
    assert len({task.query.casefold() for task in tasks}) == 60
    assert Counter(task.category for task in tasks) == {
        "exact_product": 28,
        "negative_constraint": 16,
        "multi_variant": 16,
    }
    assert {task.dataset_version for task in tasks} == {"product-search-independent-v1"}
    assert {task.split for task in tasks} == {"dev"}

    for task in tasks:
        relevant = set().union(*map(set, task.relevant_groups))
        assert relevant <= products
        assert set(task.forbidden) <= products
        assert not relevant & set(task.forbidden)
        assert task.pass_threshold == (0.6666666667 if len(task.relevant_groups) == 3 else 1.0)
        assert task.id.startswith("psv1.")
        assert task.family_id.startswith("psv1/")

    by_family = {}
    for task in tasks:
        by_family.setdefault(task.family_id, []).append(task)
    for family in by_family.values():
        assert len(family) == 2
        assert len({_signature(task) for task in family}) == 1
    assert len({_signature(task) for task in tasks}) == len(by_family)
    assert {task.critical for task in tasks if task.category == "negative_constraint"} == {True}
    assert not any(task.critical for task in tasks if task.category != "negative_constraint")


def test_fixture_has_no_public_query_or_label_overlap_with_prior_search_studies():
    catalog = json.loads(CATALOG_PATH.read_text())
    new = _tasks()
    dev = [Task.model_validate(json.loads(line)) for line in DEV_PATH.read_text().splitlines()]
    public_challenge = build_public_p14b_challenge(catalog)
    old = dev + public_challenge

    assert not {task.id for task in new} & {task.id for task in old}
    assert not {task.family_id for task in new} & {task.family_id for task in old}
    assert not {task.query.casefold() for task in new} & {task.query.casefold() for task in old}
    assert not {_signature(task) for task in new} & {_signature(task) for task in old}
