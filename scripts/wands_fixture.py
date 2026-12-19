"""Deterministic, offline WANDS task panels for the list-retrieval fixture.

The source files are public WANDS records pinned by ``prepare.py``.  This module
only turns the archived triples into gold ``Task`` objects; it does not invoke a
search implementation or expose a panel-selection strategy.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from hel.core.types import Task

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts" / "external"
DATA = ARTIFACTS / "data"
DATASET_VERSION = "wands-fixture-v1"
HASHES = {
    "query.csv": "63b61660560fecc33ec490804c7e2b81402ee3e7c31a9cbb5e03736639f68e95",
    "label.csv": "c11fe81ad62f17f56f316b0ec9630ebe8fbe1393578cb0ca4f05c17253a180ef",
    "product.csv": "d993926254572e6eba96c8fd87cc549a17fb91ad3748308036eee4cf92b10ac6",
}
_PANEL_NAMES = frozenset(("discovery", "train", "final", "original", "singles", "all"))


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _rows(name: str) -> list[dict[str, str]]:
    path = DATA / name
    _check(path.is_file() and _sha256(path) == HASHES[name], f"unexpected WANDS file: {name}")
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t", quoting=csv.QUOTE_NONE))
    _check(all(None not in row and None not in row.values() for row in rows), f"broken TSV: {name}")
    return rows


def _source() -> tuple[dict[str, str], dict[str, set[str]], list[tuple[int, tuple[str, str, str]]]]:
    queries = {row["query_id"]: row["query"] for row in _rows("query.csv")}
    _check(len(queries) == 480, "query scope drift")
    pair_labels: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in _rows("label.csv"):
        _check(row["query_id"] in queries, "label has unknown query")
        _check(row["label"] in {"Exact", "Partial", "Irrelevant"}, "unknown label")
        pair_labels[row["query_id"], row["product_id"]].add(row["label"])
    labels: dict[str, dict[str, str]] = {query_id: {} for query_id in queries}
    for (query_id, product_id), grades in pair_labels.items():
        if len(grades) == 1:
            labels[query_id][product_id] = next(iter(grades))
    exact = {
        query_id: {product_id for product_id, grade in grades.items() if grade == "Exact"}
        for query_id, grades in labels.items()
    }
    _check(sum(bool(products) for products in exact.values()) == 379, "Exact-label scope drift")

    raw_groups = json.loads((ARTIFACTS / "lists.json").read_text())
    _check(len(raw_groups) == 126, "expected 126 archived triples")
    groups: list[tuple[int, tuple[str, str, str]]] = []
    used: set[str] = set()
    for index, group in enumerate(raw_groups):
        _check(isinstance(group, list) and len(group) == 3, "invalid archived triple")
        triple = tuple(group)
        _check(
            all(isinstance(query_id, str) and query_id in queries for query_id in triple),
            "unknown list query",
        )
        _check(len(set(triple)) == 3 and not used.intersection(triple), "reused list query")
        _check(all(exact[query_id] for query_id in triple), "list query lacks Exact target")
        _check(
            all(
                exact[left].isdisjoint(exact[right])
                for n, left in enumerate(triple)
                for right in triple[n + 1 :]
            ),
            "list Exact targets overlap",
        )
        groups.append((index, triple))
        used.update(triple)
    _check(len(used) == 378 and len(set(queries) - used) == 102, "archived list coverage drift")
    return queries, exact, groups


def _partition(
    groups: list[tuple[int, tuple[str, str, str]]],
) -> dict[str, list[tuple[int, tuple[str, str, str]]]]:
    # The split depends only on stable query IDs, never on relevance scores.
    ordered = sorted(
        groups,
        key=lambda item: hashlib.sha256(
            ("wands-fixture-panel-v1:" + ",".join(sorted(item[1]))).encode()
        ).digest(),
    )
    panels = {"discovery": ordered[:24], "train": ordered[24:66], "final": ordered[66:]}
    _check(
        {name: len(panel) for name, panel in panels.items()}
        == {"discovery": 24, "train": 42, "final": 60},
        "panel size drift",
    )
    seen = [query_id for panel in panels.values() for _, triple in panel for query_id in triple]
    _check(len(seen) == len(set(seen)) == 378, "query appears in more than one allocated panel")
    return panels


def _render(parts: tuple[str, str, str], wording: str) -> str:
    # Keep final variants confined to this evaluator-side fixture.  The labels
    # returned by style() are an audit aid, not an instruction to a runtime.
    separators = {
        "archived": (", ", ", and "),
        "final-a": ("; ", "; plus "),
        "final-b": (". Also, ", ". Finally, "),
        "final-c": (" — together with ", " — and "),
    }
    first, second = separators[wording]
    return parts[0] + first + parts[1] + second + parts[2]


def _parts(queries: dict[str, str], triple: tuple[str, str, str]) -> tuple[str, str, str]:
    return queries[triple[0]], queries[triple[1]], queries[triple[2]]


def _task(
    task_id: str,
    family_id: str,
    category: str,
    query: str,
    relevant_groups: list[list[str]],
) -> Task:
    return Task(
        id=task_id,
        family_id=family_id,
        category=category,
        split="dev",
        dataset_version=DATASET_VERSION,
        query=query,
        relevant_groups=relevant_groups,
        pass_threshold=1,
    )


def _single(query_id: str, query: str, exact: set[str], family_id: str) -> Task:
    return _task("q" + query_id, family_id, "single", query, [sorted(exact)] if exact else [])


def _build() -> tuple[dict[str, tuple[Task, ...]], dict[str, str]]:
    queries, exact, groups = _source()
    panels = _partition(groups)
    result: dict[str, tuple[Task, ...]] = {}
    styles: dict[str, str] = {}

    for name in ("discovery", "train"):
        tasks: list[Task] = []
        for index, triple in panels[name]:
            family_id = f"f{index}"
            tasks.append(
                _task(
                    f"l{index}",
                    family_id,
                    "list",
                    _render(_parts(queries, triple), "archived"),
                    [sorted(exact[q]) for q in triple],
                )
            )
            guard = triple[0]
            tasks.append(_single(guard, queries[guard], exact[guard], family_id))
        result[name] = tuple(tasks)

    final_tasks: list[Task] = []
    original_tasks: list[Task] = []
    final_wordings = ("final-a",) * 20 + ("final-b",) * 20 + ("final-c",) * 20
    for (index, triple), wording in zip(panels["final"], final_wordings, strict=True):
        family_id = f"f{index}"
        task_id = f"l{index}"
        final_tasks.append(
            _task(
                task_id,
                family_id,
                "list",
                _render(_parts(queries, triple), wording),
                [sorted(exact[q]) for q in triple],
            )
        )
        original_tasks.append(
            _task(
                task_id,
                family_id,
                "list",
                _render(_parts(queries, triple), "archived"),
                [sorted(exact[q]) for q in triple],
            )
        )
        styles[task_id] = wording
        final_tasks.extend(
            _single(query_id, queries[query_id], exact[query_id], family_id) for query_id in triple
        )
    result["final"] = tuple(final_tasks)
    result["original"] = tuple(original_tasks)

    listed = {query_id for _, triple in groups for query_id in triple}
    result["singles"] = tuple(
        _single(query_id, query, exact[query_id], f"s{query_id}")
        for query_id, query in sorted(queries.items(), key=lambda item: int(item[0]))
        if query_id not in listed
    )
    family_for_query = {query_id: f"f{index}" for index, triple in groups for query_id in triple}
    result["all"] = tuple(
        _single(query_id, query, exact[query_id], family_for_query.get(query_id, f"s{query_id}"))
        for query_id, query in sorted(queries.items(), key=lambda item: int(item[0]))
    )
    _validate(result, styles, queries, exact, panels)
    return result, styles


def _validate(
    panels: dict[str, tuple[Task, ...]],
    styles: dict[str, str],
    queries: dict[str, str],
    exact: dict[str, set[str]],
    allocation: dict[
        str,
        list[tuple[int, tuple[str, str, str]]],
    ],
) -> None:
    _check(set(panels) == _PANEL_NAMES, "panel names drift")
    _check(
        {name: len(tasks) for name, tasks in panels.items()}
        == {"discovery": 48, "train": 84, "final": 240, "original": 60, "singles": 102, "all": 480},
        "task count drift",
    )
    _check(
        len(styles) == 60 and set(styles) == {task.id for task in panels["original"]},
        "final style audit drift",
    )
    _check(
        all(
            task.split == "dev" and task.pass_threshold == 1
            for tasks in panels.values()
            for task in tasks
        ),
        "task protocol drift",
    )
    _check(
        all(task.category in {"list", "single"} for tasks in panels.values() for task in tasks),
        "category drift",
    )
    for task in panels["singles"]:
        query_id = task.id.removeprefix("q")
        _check(
            task.relevant_groups == ([sorted(exact[query_id])] if exact[query_id] else []),
            "single labels drift",
        )
    for tasks in panels.values():
        _check(len({task.id for task in tasks}) == len(tasks), "duplicate task id within panel")
        for task in tasks:
            for group in task.relevant_groups:
                _check(bool(group) and len(group) == len(set(group)), "invalid relevant group")
    for tasks in (panels["discovery"], panels["train"], panels["final"], panels["original"]):
        for task in tasks:
            if task.category == "list":
                union = set().union(*(set(group) for group in task.relevant_groups))
                _check(
                    sum(map(len, task.relevant_groups)) == len(union), "list Exact groups overlap"
                )
    _check(sum(not values for values in exact.values()) == 101, "unjudged count drift")
    _check(
        len(queries) == 480 and sum(len(t.relevant_groups) for t in panels["singles"]) == 1,
        "single scope drift",
    )
    _check(set(allocation) == {"discovery", "train", "final"}, "allocation drift")
    allocated_ids: dict[str, set[str]] = {}
    allocated_text: dict[str, set[str]] = {}
    for name, triples in allocation.items():
        ids = {query_id for _, triple in triples for query_id in triple}
        normalized = {" ".join(queries[query_id].casefold().split()) for query_id in ids}
        _check(len(ids) == len(normalized), "duplicate normalized text in allocated panel")
        allocated_ids[name] = ids
        allocated_text[name] = normalized
    for left, right in (("discovery", "train"), ("discovery", "final"), ("train", "final")):
        _check(
            not allocated_ids[left].intersection(allocated_ids[right]), "query ID crosses panels"
        )
        _check(
            not allocated_text[left].intersection(allocated_text[right]),
            "query text crosses panels",
        )


_PANELS, _STYLES = _build()


def load_panel(name: str) -> list[Task]:
    """Return a fresh list for one evaluator panel, without mutable shared state."""
    if name not in _PANEL_NAMES:
        raise ValueError(f"unknown WANDS panel: {name}")
    return list(_PANELS[name])


def style(task_id: str) -> str:
    """Return the evaluator-side wording label for a final list task."""
    try:
        return _STYLES[task_id]
    except KeyError as error:
        raise ValueError(f"no final-list style for {task_id}") from error
