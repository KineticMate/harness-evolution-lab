"""Independent full-scan oracle for the optimized catalog BM25 index."""

from __future__ import annotations

import math
import random
from collections import Counter
from typing import Any

from hel.adapters.search.index import FIELDS, CatalogIndex
from hel.adapters.search.text import tokenize


def _full_scan(
    products: list[dict[str, Any]],
    terms: list[tuple[str, float]],
    field_weights: dict[str, float],
    k1: float,
    b: float,
    pool: int,
) -> list[dict[str, Any]]:
    """The pre-postings BM25 calculation, written locally as a test oracle."""
    field_tf: list[dict[str, Counter[str]]] = []
    doc_freq: Counter[str] = Counter()
    for product in products:
        fields = {
            "title": Counter(tokenize(product["title"])),
            "category": Counter(tokenize(product["category"])),
            "description": Counter(tokenize(product["description"])),
            "attributes": Counter(
                tokenize(" ".join(str(value) for value in product["attributes"].values()))
            ),
        }
        field_tf.append(fields)
        doc_freq.update({term for counts in fields.values() for term in counts})

    lengths = [
        sum(field_weights.get(field, 0.0) * sum(tf[field].values()) for field in FIELDS)
        for tf in field_tf
    ]
    average_length = sum(lengths) / max(1, len(lengths))
    scored: list[tuple[float, str, dict[str, Any]]] = []
    for product, tf, length in zip(products, field_tf, lengths, strict=True):
        score = 0.0
        for term, weight in terms:
            frequency = sum(
                field_weights.get(field, 0.0) * tf[field].get(term, 0) for field in FIELDS
            )
            if frequency <= 0:
                continue
            document_frequency = doc_freq.get(term, 0)
            inverse_frequency = math.log(
                1 + (len(products) - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            score += (
                weight
                * inverse_frequency
                * (frequency * (k1 + 1) / (frequency + k1 * (1 - b + b * length / average_length)))
            )
        if score > 0:
            scored.append((score, product["id"], product))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        {
            "id": product_id,
            "score": round(score, 6),
            "title": product["title"],
            "category": product["category"],
            "material": product["attributes"].get("material", ""),
            "attributes": product["attributes"],
        }
        for score, product_id, product in scored[:pool]
    ]


def _products() -> list[dict[str, Any]]:
    return [
        {
            "id": "a-tie",
            "title": "Copper copper cable",
            "category": "wire",
            "description": "Flexible copper cable for workshop",
            "attributes": {"material": "copper", "gauge": "2mm"},
        },
        {
            "id": "b-tie",
            "title": "Copper copper cable",
            "category": "wire",
            "description": "Flexible copper cable for workshop",
            "attributes": {"material": "copper", "gauge": "2mm"},
        },
        {
            "id": "c-mixed",
            "title": "Steel bolt",
            "category": "fastener",
            "description": "Steel steel bolt with copper coating",
            "attributes": {"material": "steel", "finish": "copper"},
        },
        {
            "id": "d-unseen",
            "title": "Paper envelope",
            "category": "mailing",
            "description": "Light paper envelope",
            "attributes": {"material": "paper", "colour": "white"},
        },
    ]


def _random_products(rng: random.Random) -> list[dict[str, Any]]:
    vocabulary = ("copper", "steel", "paper", "bolt", "cable", "box", "blue", "wide")

    def words() -> str:
        return " ".join(rng.choice(vocabulary) for _ in range(rng.randint(1, 7)))

    return [
        {
            "id": f"product-{index:02d}",
            "title": words(),
            "category": words(),
            "description": words(),
            "attributes": {"material": words(), "detail": words()},
        }
        for index in range(rng.randint(1, 12))
    ]


def _assert_equivalent(
    products: list[dict[str, Any]],
    terms: list[tuple[str, float]],
    weights: dict[str, float],
    k1: float,
    b: float,
    pool: int,
) -> None:
    assert CatalogIndex(products).search(terms, weights, k1, b, pool) == _full_scan(
        products, terms, weights, k1, b, pool
    )


def test_postings_index_matches_full_scan_for_explicit_edge_cases() -> None:
    products = _products()
    cases = [
        # Duplicate and differently weighted terms; title/category weights are deliberately zero.
        (
            [("copper", 1.0), ("copper", 0.25), ("steel", 2.0), ("missing", 7.0)],
            {"title": 0.0, "category": 0.0, "description": 1.5, "attributes": 0.5},
            1.2,
            0.75,
            10,
        ),
        # Identical documents must keep the original ID tie-break order.
        ([("copper", 1.0)], {field: 1.0 for field in FIELDS}, 0.9, 0.4, 2),
        # An unseen term and an empty pool must not create spurious postings results.
        ([("notincatalog", 4.0)], {"title": 1.0}, 2.0, 1.0, 0),
        # Only attributes participate; the other three zero weights exercise sparse matches.
        ([("paper", 1.0), ("copper", 1.0)], {"attributes": 2.0}, 2.3, 0.0, 3),
    ]
    for terms, weights, k1, b, pool in cases:
        _assert_equivalent(products, terms, weights, k1, b, pool)


def test_postings_index_matches_full_scan_for_randomized_weighted_queries() -> None:
    rng = random.Random(20261216)
    vocabulary = ("copper", "steel", "paper", "bolt", "cable", "box", "blue", "wide", "unseen")
    values = (0.0, 0.25, 0.5, 1.0, 2.0)
    for _ in range(80):
        products = _random_products(rng)
        weights = {field: rng.choice(values) for field in FIELDS}
        if not any(weights.values()):
            # All-zero weights make the original formula's average length zero;
            # test zero field weights without changing that pre-existing contract.
            weights[rng.choice(FIELDS)] = 1.0
        terms = [(rng.choice(vocabulary), rng.choice((0.0, 0.25, 1.0, 2.0))) for _ in range(6)]
        # Force a duplicate term even when the random draw happens to be unique.
        terms.append((terms[0][0], 1.5))
        _assert_equivalent(
            products,
            terms,
            weights,
            rng.choice((0.2, 1.2, 2.3)),
            rng.choice((0.0, 0.4, 1.0)),
            rng.randrange(0, len(products) + 3),
        )
