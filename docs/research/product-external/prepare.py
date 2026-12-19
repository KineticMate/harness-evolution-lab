"""Build the WANDS adapter fixture and a fixed, disjoint list workload."""

import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from urllib.request import urlopen

DOC = Path(__file__).resolve().parent
ROOT = DOC.parents[2]
ART = ROOT / "artifacts/external"
DATA = ART / "data"
P9 = DOC.parent / "product-families"
REVISION = "3b74dcf4ba29ab8ff3e6a50b5b09fc627cb882b5"
HASHES = {
    "query.csv": "63b61660560fecc33ec490804c7e2b81402ee3e7c31a9cbb5e03736639f68e95",
    "label.csv": "c11fe81ad62f17f56f316b0ec9630ebe8fbe1393578cb0ca4f05c17253a180ef",
    "product.csv": "d993926254572e6eba96c8fd87cc549a17fb91ad3748308036eee4cf92b10ac6",
}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def records(name):
    path = DATA / name
    check(sha(path) == HASHES[name], "unexpected WANDS file")
    with path.open(encoding="utf-8", newline="") as stream:
        for record in csv.DictReader(stream, delimiter="\t", quoting=csv.QUOTE_NONE):
            check(None not in record and None not in record.values(), "broken TSV")
            yield record


def products():
    for row in records("product.csv"):
        attrs = defaultdict(list)
        for part in row["product_features"].split("|"):
            key, sep, value = part.partition(":")
            if sep and key.strip() and value.strip():
                attrs[key.strip().lower()].append(value.strip())
        yield dict(
            id=row["product_id"],
            title=row["product_name"],
            category=row["product_class"],
            description=row["product_description"],
            attributes={k: " ".join(v) for k, v in attrs.items()},
        )


def annotations():
    queries = {q["query_id"]: q for q in records("query.csv")}
    pair_labels = defaultdict(set)
    for row in records("label.csv"):
        check(
            row["query_id"] in queries and row["label"] in ("Exact", "Partial", "Irrelevant"),
            "invalid row",
        )
        pair_labels[row["query_id"], row["product_id"]].add(row["label"])
    labels = {k: {} for k in queries}
    for (q, p), grades in pair_labels.items():
        if len(grades) == 1:
            labels[q][p] = next(iter(grades))
    exact = {q: {p for p, g in grades.items() if g == "Exact"} for q, grades in labels.items()}
    check(len(pair_labels) == 231873 and sum(map(len, labels.values())) == 231859, "label drift")
    check(len(queries) == 480 and sum(bool(s) for s in exact.values()) == 379, "query drift")
    return queries, labels, exact


def lists(queries, exact):
    """Shuffle by ID hash; groups may never share an exact SKU or a class."""
    for salt in range(1000):
        pool = sorted(
            (q for q in queries if exact[q]),
            key=lambda q: hashlib.sha256(f"wayfair-{salt}-{q}".encode()).digest(),
        )
        groups = []
        while len(pool) >= 3:
            chosen = []
            for q in pool:
                if all(
                    queries[q]["query_class"] != queries[p]["query_class"]
                    and exact[q].isdisjoint(exact[p])
                    for p in chosen
                ):
                    chosen.append(q)
                if len(chosen) == 3:
                    break
            if len(chosen) < 3:
                break
            groups.append(chosen)
            for q in chosen:
                pool.remove(q)
        if len(groups) == 126:
            return groups
    raise ValueError("could not construct full lists")


def inputs(queries, groups):
    singles = {"q" + i: q["query"] for i, q in queries.items()}
    combined = {
        f"list{i}": ", ".join(queries[j]["query"] for j in g[:2])
        + ", and "
        + queries[g[2]]["query"]
        for i, g in enumerate(groups)
    }
    return {**singles, **combined}


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    for name in HASHES:
        path = DATA / name
        if not path.exists():
            url = f"https://raw.githubusercontent.com/wayfair/WANDS/{REVISION}/dataset/{name}"
            with urlopen(url, timeout=90) as response:
                path.write_bytes(response.read())
    catalog = list(products())
    ids = {p["id"] for p in catalog}
    check(len(catalog) == len(ids) == 42994, "product scope")
    queries, labels, exact = annotations()
    check(all(set(v) <= ids for v in labels.values()), "unknown product")
    groups = lists(queries, exact)
    save(ART / "lists.json", groups)
    save(ART / "inputs.json", inputs(queries, groups))
    (ART / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, separators=(",", ":"))
    )
    print({name: sha(ART / name) for name in ("catalog.json", "lists.json", "inputs.json")})


if __name__ == "__main__":
    main()
