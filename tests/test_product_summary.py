from __future__ import annotations

from copy import deepcopy

import pytest

from scripts.product_summary import summarize

TASKS = {
    "furniture/chair": "furniture",
    "furniture/lamp": "furniture",
    "office/pen": "office",
    "office/paper": "office",
}
SEEDS = (11, 29, 47, 71, 97)
ARMS = ("fixed", "current", "adaptive", "gear")


def _rows() -> list[dict]:
    baseline = {task_id: int(index < 2) for index, task_id in enumerate(TASKS)}
    rows = []
    improvements = {"fixed": 0, "current": 1, "adaptive": 2, "gear": 1}
    for arm in ARMS:
        for seed in SEEDS:
            for generation in range(6):
                scores = dict(baseline)
                if generation == 5:
                    for task_id in list(TASKS)[2 : 2 + improvements[arm]]:
                        scores[task_id] = 1
                forbidden = {task_id: 0 for task_id in TASKS}
                if arm == "gear" and generation == 5:
                    forbidden["office/paper"] = 1
                rows.append(
                    {
                        "arm": arm,
                        "seed": seed,
                        "g": generation,
                        "calls": generation * (3 if arm != "fixed" else 1),
                        "scores": scores,
                        "families": dict(TASKS),
                        "forbidden": forbidden,
                    }
                )
    return rows


def test_summary_reports_curves_paired_transitions_and_forbidden_changes():
    result = summarize(_rows())
    assert result["task_set"] == {"tasks": 4, "families": 2}
    assert result["invariants"]["g0_identical"] is True
    assert result["mean_curve"]["adaptive"]["5"] == {
        "mean_successes": 4.0,
        "mean_success_pct": 100.0,
        "mean_calls": 15.0,
        "min_successes": 4,
        "max_successes": 4,
    }
    change = result["g5_vs_g0"]["adaptive"]
    assert change["transitions_mean_per_seed"] == {
        "f_to_s": 2.0,
        "s_to_f": 0.0,
        "s_to_s": 2.0,
        "f_to_f": 0.0,
    }
    assert change["mean_success_delta_pp"] == 50.0
    assert result["g5_pairwise"]["adaptive_minus_current"]["mean_success_delta_pp"] == 25.0
    assert result["g5_vs_g0"]["gear"]["forbidden_mean_per_seed"]["new_cases"] == 1.0
    assert result["per_seed"]["adaptive"]["11"]["g5_vs_g0"]["transitions"]["f_to_s"] == 2


def test_summary_rejects_drifted_g0_and_non_cumulative_calls():
    rows = _rows()
    rows[1] = deepcopy(rows[1])
    rows[1]["calls"] = -1
    with pytest.raises(ValueError, match="calls"):
        summarize(rows)

    rows = _rows()
    changed = next(
        row for row in rows if row["arm"] == "gear" and row["seed"] == 11 and row["g"] == 0
    )
    changed["scores"] = {**changed["scores"], "office/pen": 1}
    with pytest.raises(ValueError, match="G0 differs"):
        summarize(rows)


def test_summary_rejects_task_or_family_mapping_drift():
    rows = _rows()
    changed = next(
        row for row in rows if row["arm"] == "current" and row["seed"] == 29 and row["g"] == 3
    )
    changed["families"] = {**changed["families"], "office/pen": "new-family"}
    with pytest.raises(ValueError, match="family mapping drift"):
        summarize(rows)

    rows = _rows()
    changed = next(
        row for row in rows if row["arm"] == "current" and row["seed"] == 29 and row["g"] == 3
    )
    changed["scores"] = dict(list(changed["scores"].items())[:-1])
    changed["families"] = dict(list(changed["families"].items())[:-1])
    changed["forbidden"] = dict(list(changed["forbidden"].items())[:-1])
    with pytest.raises(ValueError, match="task exposure drift"):
        summarize(rows)
