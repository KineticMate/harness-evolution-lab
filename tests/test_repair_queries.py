"""Static integrity checks for the P5 blind Product Repair query fixture."""

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUERY_PATH = ROOT / "docs/research/product-repair/queries.json"
CATALOG_PATH = ROOT / "datasets/search-v1/catalog.json"
DEV_PATH = ROOT / "datasets/search-v1/dev.jsonl"
OLDER_FIXTURE_PATH = ROOT / "docs/research/product-search/queries.json"


def _read_jsonl(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _signature(task: dict[str, object]) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    groups = tuple(tuple(group) for group in task["relevant_groups"])
    return groups, tuple(task["forbidden"])


def test_p5_pool_is_complete_and_family_consistent() -> None:
    tasks = json.loads(QUERY_PATH.read_text())
    assert len(tasks) == 60
    assert {task["split"] for task in tasks} == {"dev"}
    assert {task["dataset_version"] for task in tasks} == {"2026-11-15"}
    assert len({task["id"] for task in tasks}) == len(tasks)
    assert len({task["query"] for task in tasks}) == len(tasks)

    by_family: dict[str, list[dict[str, object]]] = {}
    for task in tasks:
        by_family.setdefault(task["family_id"], []).append(task)
    assert len(by_family) == 30
    assert all(len(family) == 2 for family in by_family.values())
    assert all(len({_signature(task) for task in family}) == 1 for family in by_family.values())
    assert Counter(task["category"] for task in tasks) == {
        "specific_exclusion": 36,
        "specific_product": 12,
        "multi_item": 12,
    }


def test_p5_labels_are_coherent_with_catalog() -> None:
    tasks = json.loads(QUERY_PATH.read_text())
    catalog = json.loads(CATALOG_PATH.read_text())
    catalog_ids = {product["id"] for product in catalog}

    for task in tasks:
        groups = task["relevant_groups"]
        forbidden = task["forbidden"]
        relevant = {product_id for group in groups for product_id in group}
        assert groups and all(group for group in groups)
        assert relevant <= catalog_ids
        assert set(forbidden) <= catalog_ids
        assert relevant.isdisjoint(forbidden)
        assert task["critical"] is True
        if task["category"] == "specific_exclusion":
            assert len(groups) == 1 and len(groups[0]) == 1 and forbidden
            assert task["pass_threshold"] == 1.0
        elif task["category"] == "specific_product":
            assert len(groups) == 1 and len(groups[0]) == 1 and not forbidden
            assert task["pass_threshold"] == 1.0
        else:
            assert task["category"] == "multi_item"
            assert len(groups) == 3 and all(len(group) == 1 for group in groups)
            assert not forbidden
            assert task["pass_threshold"] == 2 / 3


def test_p5_is_disjoint_from_visible_dev_and_public_product_fixture() -> None:
    tasks = json.loads(QUERY_PATH.read_text())
    references = _read_jsonl(DEV_PATH) + json.loads(OLDER_FIXTURE_PATH.read_text())
    for field in ("id", "family_id", "query"):
        assert {task[field] for task in tasks}.isdisjoint({task[field] for task in references})
    task_signatures = {_signature(task) for task in tasks}
    reference_signatures = {_signature(task) for task in references}
    assert task_signatures.isdisjoint(reference_signatures)
