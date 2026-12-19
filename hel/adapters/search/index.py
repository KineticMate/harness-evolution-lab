"""Frozen catalog snapshot and the ``catalog_search`` tool (field-weighted BM25).

The tool is the "world" side of the search agent. It reports a *simulated* latency
and cost derived only from its arguments, so paired comparisons are reproducible
and never depend on the machine running them.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

from hel.adapters.search.catalog_intents import infer_parts
from hel.adapters.search.text import tokenize
from hel.core.util import sha256_file
from hel.replay.gateway import Tool

CATALOG_FILE = "catalog.json"
FIELDS = ("title", "category", "description", "attributes")


class CatalogIndex:
    def __init__(self, products: list[dict[str, Any]]):
        self.products = products
        self.field_tf: list[dict[str, Counter[str]]] = []
        doc_freq: Counter[str] = Counter()
        self.postings: dict[str, list[int]] = {}
        self.lengths: dict[tuple[float, ...], tuple[list[float], float]] = {}
        for index, product in enumerate(products):
            fields = {
                "title": Counter(tokenize(product["title"])),
                "category": Counter(tokenize(product["category"])),
                "description": Counter(tokenize(product["description"])),
                "attributes": Counter(
                    tokenize(" ".join(str(v) for v in product["attributes"].values()))
                ),
            }
            self.field_tf.append(fields)
            unique = {t for counter in fields.values() for t in counter}
            doc_freq.update(unique)
            for term in unique:
                self.postings.setdefault(term, []).append(index)
        self.doc_freq = doc_freq
        self.n_docs = len(products)

    def idf(self, term: str) -> float:
        df = self.doc_freq.get(term, 0)
        return math.log(1 + (self.n_docs - df + 0.5) / (df + 0.5))

    def search(
        self,
        terms: list[tuple[str, float]],
        field_weights: dict[str, float],
        k1: float,
        b: float,
        pool: int,
    ) -> list[dict[str, Any]]:
        # Exact BM25. Keep the original accumulation order for every document.
        weights = tuple(field_weights.get(f, 0.0) for f in FIELDS)
        cached = self.lengths.get(weights)
        if cached is None:
            lengths = [
                sum(field_weights.get(f, 0.0) * sum(tf[f].values()) for f in FIELDS)
                for tf in self.field_tf
            ]
            cached = lengths, sum(lengths) / max(1, len(lengths))
            if len(self.lengths) >= 8:
                self.lengths.clear()
            self.lengths[weights] = cached
        lengths, avg_len = cached
        scores: dict[int, float] = {}
        for term, weight in terms:
            for index in self.postings.get(term, []):
                tf = self.field_tf[index]
                freq = sum(field_weights.get(f, 0.0) * tf[f].get(term, 0) for f in FIELDS)
                if freq <= 0:
                    continue
                norm = freq * (k1 + 1) / (freq + k1 * (1 - b + b * lengths[index] / avg_len))
                scores[index] = scores.get(index, 0.0) + weight * self.idf(term) * norm
        scored = [
            (score, self.products[i]["id"], self.products[i])
            for i, score in scores.items()
            if score > 0
        ]
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            {
                "id": pid,
                "score": round(score, 6),
                "title": product["title"],
                "category": product["category"],
                "material": product["attributes"].get("material", ""),
                "attributes": product["attributes"],
            }
            for score, pid, product in scored[:pool]
        ]


@lru_cache(maxsize=8)
def load_index(fixture_dir: str) -> CatalogIndex:
    return CatalogIndex(json.loads((Path(fixture_dir) / CATALOG_FILE).read_text()))


def fixture_sha(fixture_dir: Path) -> str:
    return sha256_file(fixture_dir / CATALOG_FILE)


def make_tools(fixture_dir: Path) -> dict[str, Tool]:
    index = load_index(str(fixture_dir.resolve()))

    @lru_cache(maxsize=2048)
    def documents(term: str) -> frozenset[int]:
        return frozenset(
            i
            for i in index.postings.get(term, ())
            if term in index.field_tf[i]["title"] or term in index.field_tf[i]["category"]
        )

    def catalog_search(args: dict[str, Any]) -> dict[str, Any]:
        terms = [(str(t), float(w)) for t, w in args["terms"]]
        results = index.search(
            terms,
            {k: float(v) for k, v in args["field_weights"].items()},
            float(args["k1"]),
            float(args["b"]),
            int(args["pool"]),
        )
        extra = {}
        if "segment_query" in args:
            extra["segments"] = infer_parts(
                str(args["segment_query"]), min(3, int(args["part_limit"])), documents
            )
        return {
            "output": {
                **extra,
                "results": results,
                "term_doc_freq": {t: index.doc_freq.get(t, 0) for t, _ in terms},
            },
            "latency_ms": round(12.0 + 3.0 * len(terms) + 0.05 * index.n_docs, 3),
            "cost_units": round(1.0 + 0.02 * len(terms), 6),
        }

    return {"catalog_search": Tool(name="catalog_search", fn=catalog_search, writes=False)}
