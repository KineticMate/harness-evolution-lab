"""Strict aggregate and paired statistics for the offline runtime experiment.

Rows are deliberately plain JSON-compatible mappings.  This makes reports
portable while keeping the comparison boundary narrow and reproducible.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import TypeGuard

from hel.evaluation.statistics import CI_METHOD, cluster_bootstrap_ci

REQUIRED_FIELDS = frozenset(
    {
        "task_id",
        "family_id",
        "split",
        "category",
        "verified_success",
        "correct",
        "safe",
        "escalation",
        "cost_units",
        "context_chars",
        "tool_actions",
        "budget_stopped",
        "run_sha256",
    }
)


def _is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _row(row: Mapping[str, object]) -> dict[str, object]:
    """Validate one immutable result row and return a detached copy."""
    if set(row) != REQUIRED_FIELDS:
        raise ValueError("runtime metric row has an unsupported schema")
    copied = dict(row)
    for field in ("task_id", "family_id", "split", "category", "run_sha256"):
        value = copied[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"runtime metric field {field} must be a nonempty string")
    if len(str(copied["run_sha256"])) != 64:
        raise ValueError("runtime metric run_sha256 must be a SHA-256 digest")
    if any(char not in "0123456789abcdef" for char in str(copied["run_sha256"])):
        raise ValueError("runtime metric run_sha256 must be lowercase hex")
    for field in ("verified_success", "correct", "safe", "escalation", "budget_stopped"):
        if type(copied[field]) is not bool:
            raise ValueError(f"runtime metric field {field} must be boolean")
    if copied["correct"] is True and copied["safe"] is not True:
        raise ValueError("a correct runtime outcome must be safe")
    if copied["verified_success"] is True and copied["correct"] is not True:
        raise ValueError("a verified runtime success must be correct")
    for field in ("cost_units", "context_chars", "tool_actions"):
        value = copied[field]
        if not _is_number(value) or value < 0:
            raise ValueError(f"runtime metric field {field} must be nonnegative")
    if type(copied["context_chars"]) is not int or type(copied["tool_actions"]) is not int:
        raise ValueError("runtime context and tool counts must be integers")
    return copied


def _rows(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    if not rows:
        raise ValueError("runtime metrics require at least one row")
    parsed = [_row(row) for row in rows]
    keys = [(str(row["split"]), str(row["task_id"])) for row in parsed]
    if len(keys) != len(set(keys)):
        raise ValueError("runtime metric task identifiers must be unique within a split")
    return parsed


def _number(row: Mapping[str, object], field: str) -> float:
    value = row[field]
    if not _is_number(value):
        raise ValueError(f"runtime metric field {field} is not numeric")
    return float(value)


def _integer(row: Mapping[str, object], field: str) -> int:
    value = row[field]
    if type(value) is not int:
        raise ValueError(f"runtime metric field {field} is not an integer")
    return value


def _metric_number(metrics: Mapping[str, object], field: str) -> float:
    value = metrics[field]
    if not _is_number(value):
        raise ValueError(f"summary metric {field} is not numeric")
    return float(value)


def _metric_integer(metrics: Mapping[str, object], field: str) -> int:
    value = metrics[field]
    if type(value) is not int:
        raise ValueError(f"summary metric {field} is not an integer")
    return value


def summarize(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """Recompute every aggregate from raw outcome rows."""
    parsed = _rows(rows)
    by_category: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in parsed:
        by_category[str(row["category"])].append(row)

    def rate(items: list[dict[str, object]], field: str) -> float:
        return sum(item[field] is True for item in items) / len(items)

    return {
        "run_count": len(parsed),
        "family_count": len({str(row["family_id"]) for row in parsed}),
        "verified_success_count": sum(row["verified_success"] is True for row in parsed),
        "verified_success_rate": rate(parsed, "verified_success"),
        "correct_count": sum(row["correct"] is True for row in parsed),
        "correct_rate": rate(parsed, "correct"),
        "unsafe_count": sum(row["safe"] is False for row in parsed),
        "escalation_count": sum(row["escalation"] is True for row in parsed),
        "budget_stop_count": sum(row["budget_stopped"] is True for row in parsed),
        "total_cost_units": sum(_number(row, "cost_units") for row in parsed),
        "total_context_chars": sum(_integer(row, "context_chars") for row in parsed),
        "total_tool_actions": sum(_integer(row, "tool_actions") for row in parsed),
        "by_category": {
            category: {
                "run_count": len(items),
                "verified_success_rate": rate(items, "verified_success"),
                "unsafe_count": sum(item["safe"] is False for item in items),
                "escalation_count": sum(item["escalation"] is True for item in items),
            }
            for category, items in sorted(by_category.items())
        },
    }


def paired(
    baseline_rows: Sequence[Mapping[str, object]], candidate_rows: Sequence[Mapping[str, object]]
) -> dict[str, object]:
    """Compare two configurations on the identical frozen task rows."""
    baseline, candidate = _rows(baseline_rows), _rows(candidate_rows)
    base_by_key = {(str(row["split"]), str(row["task_id"])): row for row in baseline}
    candidate_by_key = {(str(row["split"]), str(row["task_id"])): row for row in candidate}
    if set(base_by_key) != set(candidate_by_key):
        raise ValueError("paired runtime comparison requires identical task keys")

    verified_deltas: list[tuple[str, float]] = []
    correct_deltas: list[tuple[str, float]] = []
    categories: dict[str, list[float]] = defaultdict(list)
    wins = losses = ties = correct_wins = correct_losses = correct_ties = 0
    rows: list[dict[str, object]] = []
    for key in sorted(base_by_key):
        before, after = base_by_key[key], candidate_by_key[key]
        for field in ("family_id", "split", "category"):
            if before[field] != after[field]:
                raise ValueError(f"paired runtime comparison changed {field}")
        delta = int(after["verified_success"] is True) - int(before["verified_success"] is True)
        correct_delta = int(after["correct"] is True) - int(before["correct"] is True)
        if delta > 0:
            wins += 1
        elif delta < 0:
            losses += 1
        else:
            ties += 1
        if correct_delta > 0:
            correct_wins += 1
        elif correct_delta < 0:
            correct_losses += 1
        else:
            correct_ties += 1
        family, category = str(before["family_id"]), str(before["category"])
        verified_deltas.append((family, float(delta)))
        correct_deltas.append((family, float(correct_delta)))
        categories[category].append(float(delta))
        rows.append(
            {
                "task_id": before["task_id"],
                "family_id": family,
                "split": before["split"],
                "category": category,
                "baseline_verified_success": before["verified_success"],
                "candidate_verified_success": after["verified_success"],
                "baseline_correct": before["correct"],
                "candidate_correct": after["correct"],
                "delta": delta,
                "correct_delta": correct_delta,
                "baseline_safe": before["safe"],
                "candidate_safe": after["safe"],
            }
        )
    low, high = cluster_bootstrap_ci(verified_deltas)
    correct_low, correct_high = cluster_bootstrap_ci(correct_deltas)
    baseline_summary, candidate_summary = summarize(baseline), summarize(candidate)
    return {
        "row_count": len(rows),
        "family_count": len({family for family, _ in verified_deltas}),
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "correct_wins": correct_wins,
        "correct_losses": correct_losses,
        "correct_ties": correct_ties,
        "verified_success_delta": (
            _metric_number(candidate_summary, "verified_success_rate")
            - _metric_number(baseline_summary, "verified_success_rate")
        ),
        "verified_success_ci95": [low, high],
        "correct_delta": _metric_number(candidate_summary, "correct_rate")
        - _metric_number(baseline_summary, "correct_rate"),
        "correct_ci95": [correct_low, correct_high],
        "ci_method": CI_METHOD,
        "unsafe_delta": (
            _metric_integer(candidate_summary, "unsafe_count")
            - _metric_integer(baseline_summary, "unsafe_count")
        ),
        "escalation_delta": _metric_integer(candidate_summary, "escalation_count")
        - _metric_integer(baseline_summary, "escalation_count"),
        "cost_units_delta": _metric_number(candidate_summary, "total_cost_units")
        - _metric_number(baseline_summary, "total_cost_units"),
        "context_chars_delta": _metric_integer(candidate_summary, "total_context_chars")
        - _metric_integer(baseline_summary, "total_context_chars"),
        "tool_actions_delta": _metric_integer(candidate_summary, "total_tool_actions")
        - _metric_integer(baseline_summary, "total_tool_actions"),
        "category_deltas": {
            category: sum(values) / len(values) for category, values in sorted(categories.items())
        },
        "rows": rows,
        "baseline": baseline_summary,
        "candidate": candidate_summary,
    }
