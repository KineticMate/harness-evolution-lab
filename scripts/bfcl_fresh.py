"""Fresh, tool-disjoint BFCL v4 split for the four-arm comparison.

The earlier pilot used 16 development and 100 held-out cases.  This module
selects a second fixed sample from the same pinned BFCL wheel.  It excludes
every previous case ID, user question and tool name.  It also keeps tool names
disjoint between its own development and test sets, so performance cannot be
explained by seeing a familiar function signature during development.
"""

from __future__ import annotations

import json
import random
from copy import deepcopy
from zipfile import ZipFile

from scripts.bfcl_cases import CATEGORIES, ROOT, WHEEL, checker, tools_for
from scripts.bfcl_cases import cases as prior_cases

OUT = ROOT / "artifacts/validation/bfcl-four-arms"
SEED = 341_217
PER_CATEGORY_PER_SPLIT = 25


def _rows(archive: ZipFile, path: str) -> list[dict]:
    return [
        json.loads(line)
        for line in archive.read("bfcl_eval/data/" + path).splitlines()
        if line.strip()
    ]


def _old_values() -> tuple[set[str], set[str], set[str]]:
    old = prior_cases()
    ids = {case["id"] for split in old.values() for case in split}
    texts = {case["text"] for split in old.values() for case in split}
    names = {
        function["name"].lower().replace(".", "_")
        for split in old.values()
        for case in split
        for function in case["function"]
    }
    return ids, texts, names


def _answers(archive: ZipFile, category: str) -> dict[str, list]:
    if category == "irrelevance":
        return {}
    filename = "possible_answer/BFCL_v4_" + category + ".json"
    return {row["id"]: row["ground_truth"] for row in _rows(archive, filename)}


def _candidates(category: str, archive: ZipFile, excluded: tuple[set[str], set[str], set[str]]):
    old_ids, old_texts, old_names = excluded
    answers = _answers(archive, category)
    filename = "BFCL_v4_" + category + ".json"
    candidates = []
    for row in _rows(archive, filename):
        if row["id"] in old_ids or len(row["question"]) != 1 or len(row["question"][0]) != 1:
            continue
        text = row["question"][0][0]["content"]
        names = {function["name"].lower().replace(".", "_") for function in row["function"]}
        if text in old_texts or not text.isascii() or names & old_names:
            continue
        try:
            tools = tools_for(row)
        except (KeyError, TypeError, ValueError):
            continue
        if len(json.dumps(tools, sort_keys=True)) > 4_000:
            continue
        truth = answers.get(row["id"], [])
        if category != "irrelevance" and not truth:
            raise ValueError(f"Missing answer for {row['id']}")
        candidates.append(
            {
                "id": row["id"],
                "category": category,
                "text": text,
                "function": row["function"],
                "truth": truth,
                "tool_names": names,
            }
        )
    return candidates


def _choose(candidates: dict[str, list[dict]]) -> list[dict]:
    """Choose balanced cases with every function name used only once."""
    quota = 2 * PER_CATEGORY_PER_SPLIT
    rng = random.Random(SEED)
    used: set[str] = set()
    picked = []
    # Parallel and multiple calls are most constrained.  Filling them first
    # leaves enough independent functions for the simpler categories.
    for category in ("parallel", "multiple", "simple_python", "irrelevance"):
        pool = candidates[category][:]
        rng.shuffle(pool)
        pool.sort(key=lambda case: len(case["tool_names"]))
        selected = []
        for case in pool:
            if not case["tool_names"] & used:
                selected.append(case)
                used.update(case["tool_names"])
                if len(selected) == quota:
                    break
        if len(selected) != quota:
            raise ValueError(f"Could only select {len(selected)} {category} cases")
        picked.extend(selected)
    return picked


def cases() -> dict[str, list[dict]]:
    """Return 100 DEV and 100 TEST cases with balanced BFCL categories."""
    checker()
    with ZipFile(WHEEL) as archive:
        candidates = {
            category: _candidates(category, archive, _old_values()) for category in CATEGORIES
        }
    selected = _choose(candidates)
    rng = random.Random(SEED + 1)
    split = {"dev": [], "test": []}
    for category in CATEGORIES:
        group = [case for case in selected if case["category"] == category]
        rng.shuffle(group)
        split["dev"].extend(group[:PER_CATEGORY_PER_SPLIT])
        split["test"].extend(group[PER_CATEGORY_PER_SPLIT:])
    for group in split.values():
        for case in group:
            case.pop("tool_names")
    return deepcopy(split)


def audit() -> dict[str, int]:
    """Check held-out provenance and that every reference answer grades."""
    from scripts.bfcl_cases import grade

    split = cases()
    old = prior_cases()
    all_new = split["dev"] + split["test"]
    all_old = old["dev"] + old["test"]
    assert len(split["dev"]) == len(split["test"]) == 100
    assert {case["id"] for case in split["dev"]}.isdisjoint(case["id"] for case in split["test"])
    assert {case["id"] for case in all_new}.isdisjoint(case["id"] for case in all_old)
    assert {case["text"] for case in all_new}.isdisjoint(case["text"] for case in all_old)
    names = [
        function["name"].lower().replace(".", "_")
        for case in all_new
        for function in case["function"]
    ]
    assert len(names) == len(set(names))
    for category in CATEGORIES:
        assert sum(case["category"] == category for case in split["dev"]) == 25
        assert sum(case["category"] == category for case in split["test"]) == 25
    for case in all_new:
        if case["category"] == "irrelevance":
            continue

        # Pick the first accepted spelling for each argument.  This is the
        # same offline reference validation used for the earlier pilot.
        def first(value):
            if isinstance(value, dict):
                return {key: first(item[0]) for key, item in value.items() if item[0] != ""}
            if isinstance(value, list):
                return [first(item) for item in value]
            return value

        calls = [
            (name.replace(".", "_"), first(arguments))
            for answer in case["truth"]
            for name, arguments in answer.items()
        ]
        assert grade(case, calls) == "ok", case["id"]
    return {
        category: sum(case["category"] == category for case in all_new) for category in CATEGORIES
    }


if __name__ == "__main__":
    print(audit())
