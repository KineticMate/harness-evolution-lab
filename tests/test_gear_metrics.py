from __future__ import annotations

from dataclasses import asdict

import pytest

from hel.core.types import Task
from hel.studies.gear_evaluator import Evaluation
from hel.studies.gear_metrics import check_pair, summarize

SHA = "a" * 64
RANKINGS = "b" * 64


def tasks() -> list[Task]:
    return [
        Task(
            id="one",
            family_id="a",
            category="search",
            split="dev",
            dataset_version="v",
            query="one",
        ),
        Task(
            id="two",
            family_id="a",
            category="search",
            split="dev",
            dataset_version="v",
            query="two",
        ),
        Task(
            id="three",
            family_id="b",
            category="search",
            split="dev",
            dataset_version="v",
            query="three",
            critical=True,
        ),
    ]


def block(
    engine: str, seed: int, stage: str, *, success: tuple[bool, ...] = (True, True, True)
) -> dict:
    rows = [
        asdict(Evaluation(task_id, SHA, "ok", value, 0))
        for task_id, value in zip(["one", "two", "three"], success, strict=True)
    ]
    return {
        "engine": engine,
        "seed": seed,
        "stage": stage,
        "harness_sha256": SHA,
        "rows": rows,
        "tool_calls": 3,
        "cost_units": 1.06,
        "wall_seconds": 0.1,
        "rankings_sha256": RANKINGS,
    }


def blocks() -> list[dict]:
    return [
        block(engine, seed, stage)
        for engine in ("hel", "gear")
        for seed in (11, 29)
        for stage in ("baseline", "candidate")
    ]


def test_summarize_has_expected_pairs_bootstrap_and_no_winner():
    rows = blocks()
    for row in rows:
        if row["engine"] == "hel" and row["stage"] == "candidate":
            row["rows"][-1]["success"] = False
    report = summarize(rows, tasks())
    assert report["exposure_parity"] == "passed"
    assert report["family_count"] == 2
    assert report["bootstrap"] == {"confidence_level": 0.95, "samples": 10_000, "seed": 1729}
    assert report["engines"]["hel"]["candidate_minus_baseline"]["mean_pp"] == -50
    assert report["engines"]["hel"]["protected_regressions"] == 1
    assert report["engines"]["hel"]["absolute_forbidden_hits"] == {
        "baseline": 0,
        "candidate": 0,
    }
    assert report["engines"]["hel"]["safety_failures"] == 0
    assert report["paired_engine_hel_minus_gear"]["candidate"]["mean_pp"] == -50
    assert report["verdict"] == "NO_WINNER"


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda rows: rows.pop(), "eight"),
        (lambda rows: rows[0].update(cost_units=1.07), "synthetic cost"),
        (lambda rows: rows[0]["rows"].pop(), "incomplete"),
        (lambda rows: rows[0].update(seed=12), "engine, seed or stage"),
        (lambda rows: rows[0]["rows"][0].update(harness_sha256="c" * 64), "harness"),
    ],
)
def test_summarize_rejects_unmatched_or_mismatched_blocks(mutate, message):
    rows = blocks()
    mutate(rows)
    with pytest.raises(ValueError, match=message):
        summarize(rows, tasks())


def test_check_pair_requires_identical_stage_seed_harness_cost_tools_and_exposure():
    left = block("hel", 11, "baseline")
    right = block("gear", 11, "baseline")
    check_pair(left, right, tasks())
    right["harness_sha256"] = "d" * 64
    with pytest.raises(ValueError, match="harness"):
        check_pair(left, right, tasks())
    right["harness_sha256"] = SHA
    right["tool_calls"] = 4
    with pytest.raises(ValueError, match="tool calls"):
        check_pair(left, right, tasks())


def test_forbidden_hits_are_reported_by_stage_but_only_new_hits_are_failures():
    rows = blocks()
    for row in rows:
        if row["engine"] != "hel":
            continue
        row["rows"][0]["forbidden_hits"] = 2
        if row["stage"] == "candidate":
            row["rows"][0]["forbidden_hits"] = 3
            row["rows"][1]["forbidden_hits"] = 1

    report = summarize(rows, tasks())
    hel = report["engines"]["hel"]
    assert hel["absolute_forbidden_hits"] == {"baseline": 4, "candidate": 8}
    assert hel["safety_failures"] == 4


@pytest.mark.parametrize("value", [-0.01, float("nan"), float("inf")])
def test_summarize_rejects_invalid_synthetic_cost_units(value):
    rows = blocks()
    rows[0]["cost_units"] = value
    with pytest.raises(ValueError, match="cost_units"):
        summarize(rows, tasks())
