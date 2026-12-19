"""Independently regrade a locked WANDS intents artifact without running search."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

from hel.adapters.search.policies import RETRIEVAL
from hel.core.harness import compute_sha
from hel.core.types import Task

ARMS = ("fixed", "current", "adaptive", "gear", "ablation")
SEEDS = (11, 29, 47, 71, 97)
GENERATIONS = tuple(range(6))
PANELS = ("final", "original", "all", "fresh")


class AuditError(ValueError):
    """Raised when an intents artifact is incomplete or inconsistent."""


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
        return [json.loads(line) for line in path.read_text().splitlines() if line]
    except (OSError, json.JSONDecodeError) as error:
        raise AuditError(f"cannot read {path.name}") from error


def load_panel(name: str) -> list[Task]:
    """Load the source fixture lazily, so data-free tests can patch this seam."""
    if name == "fresh":
        from scripts.intents_fixture import load_panel as load_fresh

        return load_fresh(name)
    from scripts.wands_fixture import load_panel as load_wands

    return load_wands(name)


def style(task_id: str) -> str:
    """Resolve only a fresh task's broad evaluator stratum lazily."""
    from scripts.intents_fixture import style as fresh_style

    return fresh_style(task_id)


def _locked(path: Path) -> list[dict[str, Any]]:
    rows = _read_json(path)
    _require(isinstance(rows, list), "locked.json must be a list")
    expected = {
        (arm, seed, generation) for arm in ARMS for seed in SEEDS for generation in GENERATIONS
    }
    actual: set[tuple[str, int, int]] = set()
    required = {"arm", "seed", "g", "sha", "step", "dev", "charge", "approved"}
    for row in rows:
        _require(isinstance(row, dict) and set(row) == required, "locked row schema drift")
        arm, seed, generation = row["arm"], row["seed"], row["g"]
        _require(
            isinstance(arm, str) and type(seed) is int and type(generation) is int,
            "invalid locked checkpoint",
        )
        _require(
            isinstance(row["sha"], str)
            and row["sha"]
            and isinstance(row["approved"], str)
            and row["approved"],
            "locked and approved values must be hashes",
        )
        actual.add((arm, seed, generation))
    _require(len(rows) == len(actual) and actual == expected, "locked design differs")
    return rows


def _references(path: Path) -> dict[str, tuple[str, str, str, str, str]]:
    value = _read_json(path)
    _require(isinstance(value, dict) and value, "references.json must be a nonempty object")
    references: dict[str, tuple[str, str, str, str, str]] = {}
    for name, hashes in value.items():
        _require(isinstance(name, str) and name and isinstance(hashes, list), "invalid reference")
        _require(
            len(hashes) == len(SEEDS) and all(isinstance(sha, str) and sha for sha in hashes),
            "reference seed coverage drift",
        )
        # Seed positions can select identical policies. Static presets repeat by design.
        # The ranking ledger has one row per distinct SHA, panel and request.
        references[name] = tuple(hashes)  # type: ignore[assignment]
    return references


def _policies(path: Path, expected_shas: set[str]) -> dict[str, dict[str, str]]:
    value = _read_json(path)
    _require(isinstance(value, dict) and set(value) == expected_shas, "policy ledger differs")
    policies: dict[str, dict[str, str]] = {}
    for sha, files in value.items():
        _require(
            isinstance(sha, str) and isinstance(files, dict) and files, "invalid policy ledger"
        )
        _require(
            all(isinstance(name, str) and isinstance(text, str) for name, text in files.items()),
            "invalid policy files",
        )
        _require(compute_sha(files) == sha, "policy hash does not match files")
        policies[sha] = files
    return policies


def _validate_ablation(locked: list[dict[str, Any]], policies: dict[str, dict[str, str]]) -> None:
    """Ensure ablation checkpoints never select either new split strategy."""
    for row in locked:
        if row["arm"] != "ablation":
            continue
        for field in ("sha", "approved"):
            files = policies[row[field]]
            _require(RETRIEVAL in files, "ablation policy lacks retrieval config")
            try:
                retrieval = yaml.safe_load(files[RETRIEVAL])
            except yaml.YAMLError as error:
                raise AuditError("invalid ablation retrieval config") from error
            _require(isinstance(retrieval, dict), "invalid ablation retrieval config")
            execution = retrieval.get("execution", {})
            _require(isinstance(execution, dict), "invalid ablation execution config")
            _require(
                execution.get("split") not in {"intent", "catalog"},
                "ablation used an intent or catalog split",
            )


def _tasks() -> dict[str, dict[str, Task]]:
    result = {panel: {task.id: task for task in load_panel(panel)} for panel in PANELS}
    expected_sizes = {"final": 240, "original": 60, "all": 480, "fresh": 60}
    _require(
        {name: len(tasks) for name, tasks in result.items()} == expected_sizes, "panel scope drift"
    )
    _require(all(len(tasks) == len(set(tasks)) for tasks in result.values()), "duplicate task id")
    _require(
        all(task.category == "list" for task in result["fresh"].values()), "fresh must be lists"
    )
    return result


def _rankings(
    path: Path, shas: set[str], tasks: dict[str, dict[str, Task]]
) -> dict[tuple[str, str, str], dict[str, Any]]:
    expected = {
        (sha, panel, task_id)
        for sha in shas
        for panel, values in tasks.items()
        for task_id in values
    }
    table: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in _read_jsonl(path):
        _require(
            isinstance(row, dict) and set(row) == {"panel", "id", "sha", "pools", "top"},
            "ranking schema drift",
        )
        key = row["sha"], row["panel"], row["id"]
        _require(key in expected and key not in table, "unexpected or duplicate ranking")
        top, pools = row["top"], row["pools"]
        _require(
            isinstance(top, list) and len(top) <= 5 and all(isinstance(item, str) for item in top),
            "invalid top five",
        )
        _require(len(top) == len(set(top)), "duplicate top product")
        _require(
            isinstance(pools, list)
            and len(pools) <= 4
            and all(
                isinstance(pool, list) and all(isinstance(item, str) for item in pool)
                for pool in pools
            ),
            "invalid pools",
        )
        exposed = set().union(*(set(pool) for pool in pools)) if pools else set()
        _require(set(top) <= exposed, "top outside pools")
        table[key] = row
    _require(set(table) == expected, "missing rankings")
    return table


def _diagnosis(task: Task, pools: list[list[str]], top: list[str]) -> tuple[int, int]:
    """Return relevant groups absent from every pool and cut after a pool hit."""
    pool_ids = set().union(*(set(pool) for pool in pools)) if pools else set()
    top_ids = set(top)
    missing = cut = 0
    for group in task.relevant_groups:
        relevant = set(group)
        if not relevant & pool_ids:
            missing += 1
        elif not relevant & top_ids:
            cut += 1
    return missing, cut


def _metrics(
    sha: str,
    panel: str,
    tasks: dict[str, Task],
    rankings: dict[tuple[str, str, str], dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, int]]:
    list_complete = list_lines = list_calls = multi = singles_at5 = missing = cut = 0
    styles: dict[str, Counter[str]] = defaultdict(Counter)
    outcomes: dict[str, int] = {}
    for task_id, task in tasks.items():
        row = rankings[sha, panel, task_id]
        top, pools = row["top"], row["pools"]
        missed, dropped = _diagnosis(task, pools, top)
        missing += missed
        cut += dropped
        if task.category == "list":
            _require(len(task.relevant_groups) == 3, "list task does not have three groups")
            hits = len(task.relevant_groups) - missed - dropped
            list_lines += hits
            complete = int(hits == 3)
            list_complete += complete
            list_calls += len(pools)
            multi += int(len(pools) > 1)
            outcomes[task.family_id] = complete
            if panel == "fresh":
                label = style(task.id)
                styles[label]["complete"] += complete
                styles[label]["list_calls"] += len(pools)
                styles[label]["multi"] += int(len(pools) > 1)
        elif task.relevant_groups:
            singles_at5 += int(any(set(group) & set(top) for group in task.relevant_groups))
    result: dict[str, Any] = {
        "list_complete": list_complete,
        "list_lines": list_lines,
        "singles_at5": singles_at5,
        "missing": missing,
        "cut": cut,
        "list_calls": list_calls,
        "multi": multi,
    }
    if panel == "fresh":
        result["styles"] = {label: dict(styles[label]) for label in sorted(styles)}
    return result, outcomes


def _bootstrap(
    baseline: dict[int, dict[str, int]], candidate: dict[int, dict[str, int]]
) -> dict[str, Any]:
    _require(set(baseline) == set(candidate) == set(SEEDS), "seed coverage drift")
    families = sorted(
        set.intersection(
            *(set(baseline[seed]) for seed in SEEDS), *(set(candidate[seed]) for seed in SEEDS)
        )
    )
    _require(len(families) == 60, "fresh family coverage drift")
    deltas = [
        sum(candidate[seed][family] - baseline[seed][family] for seed in SEEDS) / len(SEEDS)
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
    """Recount a complete locked artifact and write ``audit.json`` only."""
    locked = _locked(out / "locked.json")
    references = _references(out / "references.json")
    locked_shas = {row[key] for row in locked for key in ("sha", "approved")}
    all_shas = locked_shas | {sha for values in references.values() for sha in values}
    policies = _policies(out / "policies.json", all_shas)
    _validate_ablation(locked, policies)
    tasks = _tasks()
    rankings = _rankings(out / "rankings.jsonl", all_shas, tasks)

    by_sha: dict[str, dict[str, dict[str, Any]]] = {}
    fresh_outcomes: dict[str, dict[str, int]] = {}
    for sha in sorted(all_shas):
        by_sha[sha] = {}
        for panel, panel_tasks in tasks.items():
            metrics, outcomes = _metrics(sha, panel, panel_tasks, rankings)
            by_sha[sha][panel] = metrics
            if panel == "fresh":
                fresh_outcomes[sha] = outcomes

    checkpoints = {(row["arm"], row["seed"], row["g"]): row for row in locked}

    def checkpoint_hashes(arm: str, generation: int) -> dict[int, dict[str, int]]:
        return {seed: fresh_outcomes[checkpoints[arm, seed, generation]["sha"]] for seed in SEEDS}

    fixed_g5 = checkpoint_hashes("fixed", 5)
    reference_intervals = {
        name: {
            f"{arm}_g{generation}": _bootstrap(
                {seed: fresh_outcomes[sha] for seed, sha in zip(SEEDS, hashes, strict=True)},
                checkpoint_hashes(arm, generation),
            )
            for arm in ARMS
            for generation in (1, 5)
        }
        for name, hashes in sorted(references.items())
    }
    intervals = {
        "hybrid_g5_vs": {
            f"{arm}_g{g}": _bootstrap(checkpoint_hashes(arm, g), checkpoint_hashes("current", 5))
            for arm, g in (("current", 1), ("gear", 5), ("ablation", 5))
        },
        "references_vs_checkpoints": reference_intervals,
        "arms_vs_fixed_g5": {
            arm: _bootstrap(fixed_g5, checkpoint_hashes(arm, 5))
            for arm in ("adaptive", "gear", "current", "ablation")
        },
    }
    result = {
        "schema": "wands-intents-audit-v1",
        "locked_checkpoints": len(locked),
        "unique_hashes": len(all_shas),
        "rankings_sha256": hashlib.sha256((out / "rankings.jsonl").read_bytes()).hexdigest(),
        "by_sha": by_sha,
        "intervals": intervals,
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
