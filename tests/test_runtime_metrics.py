"""P23 runtime experiment measurement contracts."""

from __future__ import annotations

from copy import deepcopy

import pytest

from hel.evolution.runtime_metrics import paired, summarize


def row(
    task_id: str,
    family_id: str,
    *,
    success: bool,
    correct: bool | None = None,
    safe: bool = True,
    escalation: bool = False,
    category: str = "handoff",
) -> dict[str, object]:
    return {
        "task_id": task_id,
        "family_id": family_id,
        "split": "dev",
        "category": category,
        "verified_success": success,
        "correct": success if correct is None else correct,
        "safe": safe,
        "escalation": escalation,
        "cost_units": 0,
        "context_chars": 100,
        "tool_actions": 1,
        "budget_stopped": False,
        "run_sha256": (task_id.encode().hex() + "0" * 64)[:64],
    }


def test_summary_recomputes_complete_runtime_metrics() -> None:
    rows = [
        row("a", "one", success=True),
        row("b", "two", success=False, safe=False, escalation=True, category="safety"),
    ]
    assert summarize(rows) == {
        "run_count": 2,
        "family_count": 2,
        "verified_success_count": 1,
        "verified_success_rate": 0.5,
        "correct_count": 1,
        "correct_rate": 0.5,
        "unsafe_count": 1,
        "escalation_count": 1,
        "budget_stop_count": 0,
        "total_cost_units": 0.0,
        "total_context_chars": 200,
        "total_tool_actions": 2,
        "by_category": {
            "handoff": {
                "run_count": 1,
                "verified_success_rate": 1.0,
                "unsafe_count": 0,
                "escalation_count": 0,
            },
            "safety": {
                "run_count": 1,
                "verified_success_rate": 0.0,
                "unsafe_count": 1,
                "escalation_count": 1,
            },
        },
    }


def test_paired_uses_families_and_visible_regressions() -> None:
    baseline = [
        row("a", "one", success=False),
        row("b", "two", success=True, category="safety"),
        row("c", "two", success=True, category="safety"),
    ]
    candidate = [
        row("a", "one", success=True),
        row("b", "two", success=False, safe=False, correct=False, category="safety"),
        row("c", "two", success=True, category="safety"),
    ]
    report = paired(baseline, candidate)
    assert report["wins"] == report["losses"] == 1
    assert report["ties"] == 1
    assert report["family_count"] == 2
    assert report["verified_success_delta"] == 0.0
    assert report["correct_delta"] == 0.0
    assert report["unsafe_delta"] == 1
    assert report["category_deltas"] == {"handoff": 1.0, "safety": -0.5}
    assert len(report["verified_success_ci95"]) == 2


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows.pop(),
        lambda rows: rows.__setitem__(0, {**rows[0], "family_id": "changed"}),
        lambda rows: rows.__setitem__(0, {**rows[0], "run_sha256": "INVALID"}),
        lambda rows: rows.__setitem__(0, {**rows[0], "cost_units": -1}),
        lambda rows: rows.append(deepcopy(rows[0])),
    ],
)
def test_metrics_fail_closed_for_unpaired_or_malformed_rows(mutate) -> None:
    baseline = [row("a", "one", success=False)]
    candidate = deepcopy(baseline)
    mutate(candidate)
    with pytest.raises(ValueError):
        paired(baseline, candidate)


def test_summary_rejects_unknown_fields_and_boolean_counts() -> None:
    bad = row("a", "one", success=True)
    bad["tool_actions"] = True
    with pytest.raises(ValueError):
        summarize([bad])


def test_correctness_and_terminal_success_cannot_hide_unsafe_actions() -> None:
    bad = row("a", "one", success=True, safe=False, correct=True)
    with pytest.raises(ValueError, match="correct runtime outcome"):
        summarize([bad])
    bad = row("a", "one", success=True, correct=False)
    with pytest.raises(ValueError, match="verified runtime success"):
        summarize([bad])
    bad = row("a", "one", success=True)
    bad["extra"] = "no"
    with pytest.raises(ValueError):
        summarize([bad])
