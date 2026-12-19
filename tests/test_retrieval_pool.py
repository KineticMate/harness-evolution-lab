from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from hel.core.types import Task
from scripts.p14b_fresh import build

REPO = Path(__file__).resolve().parents[1]


def _read(path: Path) -> list[dict[str, Any]]:
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text().splitlines() if line]
    return json.loads(path.read_text())


def _signature(query: dict[str, Any]) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    return (
        tuple(sorted(tuple(sorted(group)) for group in query["relevant_groups"])),
        tuple(sorted(query["forbidden"])),
    )


def test_retrieval_pool_shape_and_catalog_references():
    queries = _read(REPO / "docs/research/product-retrieval/queries.json")
    catalog = _read(REPO / "datasets/search-v1/catalog.json")
    catalog_ids = {product["id"] for product in catalog}

    assert len(queries) == 60
    assert len({query["id"] for query in queries}) == 60
    assert len({query["family_id"] for query in queries}) == 30
    assert Counter(query["category"] for query in queries) == {
        "specific_exclusion": 24,
        "broad_intent": 14,
        "vocabulary_retrieval": 10,
        "multi_item": 12,
    }
    assert all(query["split"] == "dev" for query in queries)
    assert all(query["dataset_version"] == "2026-11-15" for query in queries)

    families: dict[str, list[dict[str, Any]]] = {}
    for query in queries:
        families.setdefault(query["family_id"], []).append(query)
        Task.model_validate(query)
        labels = set().union(*map(set, query["relevant_groups"]))
        assert labels <= catalog_ids
        assert set(query["forbidden"]) <= catalog_ids
        assert not labels & set(query["forbidden"])
    assert all(len(members) == 2 for members in families.values())
    assert (
        sum(members[0]["category"] == "specific_exclusion" for members in families.values()) == 12
    )
    assert (
        sum(
            members[0]["category"] in {"broad_intent", "vocabulary_retrieval"}
            for members in families.values()
        )
        == 12
    )
    assert sum(members[0]["category"] == "multi_item" for members in families.values()) == 6
    assert all(
        len(members[0]["relevant_groups"]) == 3 and members[0]["pass_threshold"] == 2 / 3
        for members in families.values()
        if members[0]["category"] == "multi_item"
    )
    assert all(
        members[0]["forbidden"]
        for members in families.values()
        if members[0]["category"] == "specific_exclusion"
    )


def test_retrieval_pool_is_disjoint_from_visible_material():
    pool = _read(REPO / "docs/research/product-retrieval/queries.json")
    visible = _read(REPO / "datasets/search-v1/dev.jsonl")
    visible += _read(REPO / "docs/research/product-search/queries.json")
    visible += _read(REPO / "docs/research/product-repair/queries.json")
    catalog = _read(REPO / "datasets/search-v1/catalog.json")
    visible += [task.__dict__ for task in build(catalog)]

    for field in ("id", "family_id"):
        assert not {query[field] for query in pool} & {query[field] for query in visible}
    assert not {query["query"].casefold() for query in pool} & {
        query["query"].casefold() for query in visible
    }
    signatures = {_signature(query) for query in pool}
    assert len(signatures) == 30
    assert not signatures & {_signature(query) for query in visible}
