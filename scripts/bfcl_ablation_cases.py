"""A frozen third BFCL v4 sample for the ablation study.

This sample shares no question or case identifier with either preceding BFCL
study.  Selection also prefers functions unseen in those studies, then avoids
repeating functions inside this sample whenever the public data permits it.
"""

from __future__ import annotations

import json
import random
from copy import deepcopy
from zipfile import ZipFile

from scripts.bfcl_cases import CATEGORIES, WHEEL, checker, grade, tools_for
from scripts.bfcl_cases import cases as pilot_cases
from scripts.bfcl_fresh import cases as four_arm_cases

SEED = 451_217
PER_CATEGORY = 25


def _rows(archive: ZipFile, path: str) -> list[dict]:
    return [
        json.loads(line)
        for line in archive.read("bfcl_eval/data/" + path).splitlines()
        if line.strip()
    ]


def _prior() -> tuple[set[str], set[str], set[str]]:
    earlier = list(pilot_cases().values()) + list(four_arm_cases().values())
    flat = [case for group in earlier for case in group]
    return (
        {case["id"] for case in flat},
        {case["text"] for case in flat},
        {
            function["name"].lower().replace(".", "_")
            for case in flat
            for function in case["function"]
        },
    )


def _answers(archive: ZipFile, category: str) -> dict[str, list]:
    if category == "irrelevance":
        return {}
    filename = "possible_answer/BFCL_v4_" + category + ".json"
    return {row["id"]: row["ground_truth"] for row in _rows(archive, filename)}


def _candidates(category: str, archive: ZipFile) -> list[dict]:
    prior_ids, prior_texts, prior_tools = _prior()
    answers = _answers(archive, category)
    candidates = []
    for row in _rows(archive, "BFCL_v4_" + category + ".json"):
        if row["id"] in prior_ids or len(row["question"]) != 1 or len(row["question"][0]) != 1:
            continue
        text = row["question"][0][0]["content"]
        names = {function["name"].lower().replace(".", "_") for function in row["function"]}
        if text in prior_texts or not text.isascii():
            continue
        try:
            tool_spec = tools_for(row)
        except (KeyError, TypeError, ValueError):
            continue
        if len(json.dumps(tool_spec, sort_keys=True)) > 4_000:
            continue
        truth = answers.get(row["id"], [])
        if category != "irrelevance" and not truth:
            continue
        candidates.append(
            {
                "id": row["id"],
                "category": category,
                "text": text,
                "function": row["function"],
                "truth": truth,
                "tool_names": names,
                "prior_overlap": len(names & prior_tools),
            }
        )
    return candidates


def _select(candidates: dict[str, list[dict]]) -> list[dict]:
    rng = random.Random(SEED)
    selected = []
    used = set()
    # This greedy pass minimizes reused old functions first and reuse within this
    # sample second.  It keeps a deterministic random tie-breaker.
    for category in ("parallel", "multiple", "simple_python", "irrelevance"):
        pool = candidates[category][:]
        rng.shuffle(pool)
        pool.sort(key=lambda case: (case["prior_overlap"], len(case["tool_names"] & used)))
        chosen = []
        for case in pool:
            if len(chosen) == PER_CATEGORY:
                break
            chosen.append(case)
            used.update(case["tool_names"])
        if len(chosen) != PER_CATEGORY:
            raise ValueError(f"Insufficient {category} cases")
        selected.extend(chosen)
    for case in selected:
        case.pop("prior_overlap")
        case.pop("tool_names")
    return selected


def cases() -> list[dict]:
    """Return 100 balanced, reproducible held-out cases."""
    checker()
    with ZipFile(WHEEL) as archive:
        candidates = {category: _candidates(category, archive) for category in CATEGORIES}
    return deepcopy(_select(candidates))


def _first(value):
    if isinstance(value, dict):
        return {key: _first(item[0]) for key, item in value.items() if item[0] != ""}
    if isinstance(value, list):
        return [_first(item) for item in value]
    return value


def audit() -> dict[str, int]:
    """Validate disjoint provenance and reference answers without API use."""
    selected = cases()
    prior_ids, prior_texts, prior_tools = _prior()
    assert len(selected) == 100
    assert {case["id"] for case in selected}.isdisjoint(prior_ids)
    assert {case["text"] for case in selected}.isdisjoint(prior_texts)
    for category in CATEGORIES:
        assert sum(case["category"] == category for case in selected) == PER_CATEGORY
    for case in selected:
        if case["category"] == "irrelevance":
            continue
        calls = [
            (name.replace(".", "_"), _first(arguments))
            for answer in case["truth"]
            for name, arguments in answer.items()
        ]
        assert grade(case, calls) == "ok", case["id"]
    names = {
        function["name"].lower().replace(".", "_")
        for case in selected
        for function in case["function"]
    }
    return {
        "cases": len(selected),
        "distinct_tools": len(names),
        "tools_reused_from_prior": len(names & prior_tools),
    }


if __name__ == "__main__":
    print(audit())
