"""Independently regrade locked WANDS rankings without running product search."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from hel.core.types import Task

ARMS = ("fixed", "current", "adaptive", "gear", "ablation")
SEEDS = (11, 29, 47, 71, 97)
GENERATIONS = tuple(range(6))
PANELS = ("final", "original", "all")


def load_panel(name: str) -> list[Task]:
    """Load fixture data only when a real audit needs it."""
    from scripts.wands_fixture import load_panel as fixture_load_panel

    return fixture_load_panel(name)


def style(task_id: str) -> str:
    """Resolve the evaluator-side final wording label lazily."""
    from scripts.wands_fixture import style as fixture_style

    return fixture_style(task_id)


class AuditError(ValueError):
    """Raised when an artifact cannot be independently regraded."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AuditError(message)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise AuditError(f"cannot read {path.name}") from error


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text().splitlines()
        return [json.loads(line) for line in lines if line]
    except (OSError, json.JSONDecodeError) as error:
        raise AuditError(f"cannot read {path.name}") from error


def _lock(path: Path) -> list[dict[str, Any]]:
    rows = _read_json(path)
    _require(isinstance(rows, list), "locked.json must be a list")
    expected = {
        (arm, seed, generation) for arm in ARMS for seed in SEEDS for generation in GENERATIONS
    }
    actual = set()
    lock_rows: list[dict[str, Any]] = []
    for row in rows:
        _require(isinstance(row, dict), "invalid lock row")
        _require({"arm", "seed", "g", "sha", "approved"} <= set(row), "incomplete lock row")
        key = row["arm"], row["seed"], row["g"]
        _require(
            isinstance(row["sha"], str)
            and row["sha"] != ""
            and isinstance(row["approved"], str)
            and row["approved"] != "",
            "invalid locked hash",
        )
        actual.add(key)
        lock_rows.append(row)
    _require(len(rows) == len(actual) and actual == expected, "locked design differs")
    return lock_rows


def _task_index() -> dict[str, dict[str, Task]]:
    return {panel: {task.id: task for task in load_panel(panel)} for panel in PANELS}


def _rankings(
    path: Path, expected_shas: set[str], tasks: dict[str, dict[str, Task]]
) -> dict[tuple[str, str, str], dict[str, Any]]:
    expected = {
        (sha, panel, task_id)
        for sha in expected_shas
        for panel, values in tasks.items()
        for task_id in values
    }
    table: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in _read_jsonl(path):
        _require(isinstance(row, dict), "invalid ranking row")
        _require({"panel", "id", "sha", "top", "pools"} <= set(row), "incomplete ranking row")
        key = row["sha"], row["panel"], row["id"]
        _require(key in expected and key not in table, "unexpected or duplicate ranking")
        top, pools = row["top"], row["pools"]
        _require(
            isinstance(top, list)
            and len(top) <= 5
            and all(isinstance(product, str) for product in top),
            "invalid top five",
        )
        _require(len(top) == len(set(top)), "duplicate top product")
        _require(
            isinstance(pools, list)
            and all(
                isinstance(pool, list) and all(isinstance(product, str) for product in pool)
                for pool in pools
            ),
            "invalid pools",
        )
        _require(
            set(top) <= set().union(*(set(pool) for pool in pools)) if pools else not top,
            "top outside pools",
        )
        table[key] = row
    _require(set(table) == expected, "missing rankings")
    return table


def _hit(task: Task, top: list[str]) -> int:
    return int(any(not set(group).isdisjoint(top) for group in task.relevant_groups))


def _metrics(
    sha: str, panel: str, tasks: dict[str, Task], rows: dict[tuple[str, str, str], dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, int]]:
    lists: Counter[int] = Counter()
    styles: dict[str, Counter[str]] = defaultdict(Counter)
    singles_at5 = singles_eligible = singles_unjudged = calls = 0
    outcomes: dict[str, int] = {}
    for task_id, task in tasks.items():
        row = rows[sha, panel, task_id]
        top = row["top"]
        calls += len(row["pools"])
        if task.category == "list":
            hits = sum(not set(group).isdisjoint(top) for group in task.relevant_groups)
            _require(len(task.relevant_groups) == 3, "list task does not have three groups")
            lists[hits] += 1
            outcomes[task.family_id] = int(hits == 3)
            if panel == "final":
                label = style(task.id)
                styles[label]["lists"] += 1
                styles[label]["complete"] += int(hits == 3)
                styles[label]["lines"] += hits
        else:
            if task.relevant_groups:
                singles_eligible += 1
                singles_at5 += _hit(task, top)
            else:
                singles_unjudged += 1
    return (
        {
            "calls": calls,
            "list_tasks": sum(lists.values()),
            "list_lines": sum(hits * count for hits, count in lists.items()),
            "list_complete": lists[3],
            "lists_0": lists[0],
            "lists_1": lists[1],
            "lists_2": lists[2],
            "lists_3": lists[3],
            "singles_eligible": singles_eligible,
            "singles_unjudged": singles_unjudged,
            "singles_at5": singles_at5,
            "style_breakdown": {label: dict(counts) for label, counts in sorted(styles.items())},
        },
        outcomes,
    )


def _bootstrap(
    fixed: dict[int, dict[str, int]], candidate: dict[int, dict[str, int]]
) -> dict[str, Any]:
    _require(set(fixed) == set(candidate) == set(SEEDS), "G5 seed coverage drift")
    families = sorted(
        set.intersection(
            *(set(fixed[seed]) for seed in SEEDS), *(set(candidate[seed]) for seed in SEEDS)
        )
    )
    _require(len(families) == 60, "final family coverage drift")
    deltas = [
        sum(candidate[seed][family] - fixed[seed][family] for seed in SEEDS) / len(SEEDS)
        for family in families
    ]
    rng = random.Random(1729)
    samples = sorted(
        100 * sum(rng.choices(deltas, k=len(deltas))) / len(deltas) for _ in range(10_000)
    )
    return {
        "families": len(families),
        "mean_delta_pp": round(100 * sum(deltas) / len(deltas), 6),
        "ci95_pp": [round(samples[249], 6), round(samples[9749], 6)],
    }


def audit(out: Path) -> dict[str, Any]:
    """Recount a complete locked artifact and write no search results itself."""
    locked = _lock(out / "locked.json")
    tasks = _task_index()
    shas = {row[variant] for row in locked for variant in ("sha", "approved")}
    rankings = _rankings(out / "rankings.jsonl", shas, tasks)
    by_checkpoint: list[dict[str, Any]] = []
    outcomes: dict[str, dict[tuple[str, int], dict[str, int]]] = {"sha": {}, "approved": {}}
    for row in locked:
        checkpoint = {key: row[key] for key in ("arm", "seed", "g", "sha", "approved")}
        checkpoint["panels"] = {}
        checkpoint["approved_panels"] = {}
        for variant, destination in (
            ("sha", checkpoint["panels"]),
            ("approved", checkpoint["approved_panels"]),
        ):
            for panel, panel_tasks in tasks.items():
                metrics, family_outcomes = _metrics(row[variant], panel, panel_tasks, rankings)
                destination[panel] = metrics
                if panel == "final" and row["g"] == 5:
                    outcomes[variant][row["arm"], row["seed"]] = family_outcomes
        by_checkpoint.append(checkpoint)
    comparisons = {
        variant: {
            arm: _bootstrap(
                {seed: outcomes[variant]["fixed", seed] for seed in SEEDS},
                {seed: outcomes[variant][arm, seed] for seed in SEEDS},
            )
            for arm in ("current", "adaptive", "gear", "ablation")
        }
        for variant in outcomes
    }
    current_vs_ablation = {
        variant: _bootstrap(
            {seed: outcomes[variant]["ablation", seed] for seed in SEEDS},
            {seed: outcomes[variant]["current", seed] for seed in SEEDS},
        )
        for variant in outcomes
    }
    digest = hashlib.sha256((out / "rankings.jsonl").read_bytes()).hexdigest()
    result = {
        "schema": "wands-audit-v1",
        "locked_checkpoints": len(locked),
        "unique_hashes": len(shas),
        "rankings_sha256": digest,
        "checkpoints": by_checkpoint,
        "paired_bootstrap_g5_vs_fixed": comparisons,
        "paired_bootstrap_g5_current_vs_ablation": current_vs_ablation,
    }
    (out / "audit.json").write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    result = audit(args.out)
    print(f"Audited {result['locked_checkpoints']} locked checkpoints")


if __name__ == "__main__":
    main()
