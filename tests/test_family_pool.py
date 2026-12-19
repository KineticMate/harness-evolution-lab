"""Static integrity checks for the independently authored product-family DEV pool."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from hel.core.types import Task
from scripts.p14b_fresh import build

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "docs/research/product-families/queries.json"
CATALOG = ROOT / "datasets/search-v1/catalog.json"
PUBLIC_POOLS = (
    ROOT / "docs/research/product-search/queries.json",
    ROOT / "docs/research/product-repair/queries.json",
    ROOT / "docs/research/product-retrieval/queries.json",
)


def _records(path: Path) -> list[dict[str, object]]:
    return json.loads(path.read_text(encoding="utf-8"))


def _signature(record: dict[str, object]) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    groups = record["relevant_groups"]
    forbidden = record["forbidden"]
    return (
        tuple(sorted(tuple(sorted(group)) for group in groups)),
        tuple(sorted(forbidden)),
    )


def test_family_pool_is_a_fresh_valid_paired_dev_fixture() -> None:
    records = _records(FIXTURE)
    catalog_ids = {row["id"] for row in _records(CATALOG)}

    assert len(records) == 60
    assert {record["split"] for record in records} == {"dev"}
    assert {record["dataset_version"] for record in records} == {"2026-11-15"}
    assert len({record["id"] for record in records}) == len(records)
    assert len({str(record["query"]).casefold() for record in records}) == len(records)

    families = Counter(str(record["family_id"]) for record in records)
    assert len(families) == 30
    assert set(families.values()) == {2}
    assert Counter(str(record["category"]) for record in records) == {
        "specific_exclusion": 20,
        "broad_intent": 12,
        "vocabulary_retrieval": 8,
        "multi_item": 20,
    }

    by_family: dict[str, list[dict[str, object]]] = {}
    for record in records:
        by_family.setdefault(str(record["family_id"]), []).append(record)
    for paired_records in by_family.values():
        first, second = paired_records
        assert _signature(first) == _signature(second)
        assert {
            key: first[key]
            for key in ("category", "pass_threshold", "critical", "split", "dataset_version")
        } == {
            key: second[key]
            for key in ("category", "pass_threshold", "critical", "split", "dataset_version")
        }

    for record in records:
        Task.model_validate(record)
        relevant = {product for group in record["relevant_groups"] for product in group}
        forbidden = set(record["forbidden"])
        assert relevant <= catalog_ids
        assert forbidden <= catalog_ids
        assert relevant.isdisjoint(forbidden)
        if record["category"] == "multi_item":
            assert len(record["relevant_groups"]) == 3
            assert record["pass_threshold"] == 2 / 3

    candidate_signatures = [_signature(record) for record in records]
    assert len(set(candidate_signatures)) == 30

    representatives = (paired_records[0] for paired_records in by_family.values())
    accepted_ids = [
        product
        for record in representatives
        for group in record["relevant_groups"]
        for product in group
    ]
    assert len(accepted_ids) == len(set(accepted_ids))

    public = [record for path in PUBLIC_POOLS for record in _records(path)]
    fresh = [task.model_dump() for task in build(_records(CATALOG))]
    existing_signatures = {_signature(record) for record in [*public, *fresh]}
    assert set(candidate_signatures).isdisjoint(existing_signatures)
