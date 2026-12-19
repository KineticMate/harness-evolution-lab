"""Fail-closed summary for the independent Product Search comparison.

The input contains one frozen, externally evaluated result per arm, seed and
generation.  The five search seeds are optimisation repetitions, not five
independent task samples.  Family-level confidence intervals therefore average
their outcomes within each family before resampling families.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from scripts.p14b_lab import SEEDS

ARMS = ("fixed", "current", "adaptive", "gear")
GENERATIONS = tuple(range(6))
REQUIRED_ROW_FIELDS = frozenset({"arm", "seed", "g", "calls", "scores", "families", "forbidden"})
BOOTSTRAP_SAMPLES = 10_000
BOOTSTRAP_SEED = 1729


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate and summarize exactly four Product Search optimisation arms.

    This function deliberately accepts only raw outcome rows.  It computes all
    aggregates again and refuses data with a changed G0, task exposure, family
    mapping, or cumulative training-call counter.
    """
    indexed = _index(rows)
    reference_scores, reference_families, reference_forbidden = _validate_parity(indexed)
    task_ids = tuple(sorted(reference_scores))
    curves = {
        arm: {str(g): _generation(indexed, arm, g, task_ids) for g in GENERATIONS} for arm in ARMS
    }
    per_seed = {
        arm: {
            str(seed): {
                "curve": {
                    str(g): _seed_generation(indexed[(arm, seed, g)], task_ids) for g in GENERATIONS
                },
                "g5_vs_g0": _paired(
                    indexed[(arm, seed, 0)], indexed[(arm, seed, 5)], task_ids, reference_families
                ),
            }
            for seed in SEEDS
        }
        for arm in ARMS
    }
    g5_vs_g0 = {
        arm: _paired_rows(
            [indexed[(arm, seed, 0)] for seed in SEEDS],
            [indexed[(arm, seed, 5)] for seed in SEEDS],
            task_ids,
            reference_families,
        )
        for arm in ARMS
    }
    g5_pairwise = {
        f"{candidate}_minus_{baseline}": _paired_rows(
            [indexed[(baseline, seed, 5)] for seed in SEEDS],
            [indexed[(candidate, seed, 5)] for seed in SEEDS],
            task_ids,
            reference_families,
        )
        for candidate_index, candidate in enumerate(ARMS)
        for baseline in ARMS[:candidate_index]
    }
    return {
        "schema": "product-search-summary-v1",
        "arms": list(ARMS),
        "seeds": list(SEEDS),
        "generations": list(GENERATIONS),
        "task_set": {"tasks": len(task_ids), "families": len(set(reference_families.values()))},
        "invariants": {
            "complete_design": True,
            "g0_identical": True,
            "task_exposure_identical": True,
            "family_mapping_identical": True,
            "calls_cumulative": True,
        },
        "mean_curve": curves,
        "per_seed": per_seed,
        "g5_vs_g0": g5_vs_g0,
        "g5_pairwise": g5_pairwise,
    }


def _index(rows: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int, int], dict[str, Any]]:
    expected = {(arm, seed, g) for arm in ARMS for seed in SEEDS for g in GENERATIONS}
    if len(rows) != len(expected):
        raise ValueError(f"Product Search needs exactly {len(expected)} result rows")
    indexed: dict[tuple[str, int, int], dict[str, Any]] = {}
    for value in rows:
        if set(value) != REQUIRED_ROW_FIELDS:
            raise ValueError("Product Search result row has an unsupported schema")
        row = dict(value)
        arm, seed, generation = row["arm"], row["seed"], row["g"]
        key = (arm, seed, generation)
        if not isinstance(arm, str) or type(seed) is not int or type(generation) is not int:
            raise ValueError("Product Search arm, seed and generation are invalid")
        if key not in expected or key in indexed:
            raise ValueError("Product Search rows are duplicate or unexpected")
        _validate_row(row)
        indexed[key] = row
    if set(indexed) != expected:
        raise ValueError("Product Search has missing result rows")
    return indexed


def _validate_row(row: Mapping[str, Any]) -> None:
    calls = row["calls"]
    if type(calls) is not int or calls < 0:
        raise ValueError("Product Search calls must be a nonnegative integer")
    scores, families, forbidden = row["scores"], row["families"], row["forbidden"]
    if not all(isinstance(value, dict) for value in (scores, families, forbidden)):
        raise ValueError("Product Search task maps must be dictionaries")
    if not scores or set(scores) != set(families) or set(scores) != set(forbidden):
        raise ValueError("Product Search task exposure is incomplete")
    for task_id, score in scores.items():
        if (
            not isinstance(task_id, str)
            or not task_id
            or type(score) is not int
            or score not in (0, 1)
        ):
            raise ValueError("Product Search scores must be binary integers")
        family = families[task_id]
        if not isinstance(family, str) or not family:
            raise ValueError("Product Search family IDs must be nonempty strings")
        hit = forbidden[task_id]
        if type(hit) is not int or hit < 0:
            raise ValueError("Product Search forbidden counts must be nonnegative integers")


def _validate_parity(
    indexed: Mapping[tuple[str, int, int], Mapping[str, Any]],
) -> tuple[dict[str, int], dict[str, str], dict[str, int]]:
    first = indexed[(ARMS[0], SEEDS[0], 0)]
    scores = dict(first["scores"])
    families = dict(first["families"])
    forbidden = dict(first["forbidden"])
    for key, row in indexed.items():
        if set(row["scores"]) != set(scores):
            raise ValueError(f"Product Search task exposure drift at {key}")
        if row["families"] != families:
            raise ValueError(f"Product Search family mapping drift at {key}")
    for arm in ARMS:
        for seed in SEEDS:
            row = indexed[(arm, seed, 0)]
            if row["scores"] != scores or row["forbidden"] != forbidden:
                raise ValueError(f"Product Search G0 differs at arm {arm}, seed {seed}")
            previous = -1
            for generation in GENERATIONS:
                calls = indexed[(arm, seed, generation)]["calls"]
                if calls < previous:
                    raise ValueError(
                        f"Product Search calls are not cumulative at arm {arm}, seed {seed}"
                    )
                previous = calls
    return scores, families, forbidden


def _generation(
    indexed: Mapping[tuple[str, int, int], Mapping[str, Any]],
    arm: str,
    generation: int,
    task_ids: Sequence[str],
) -> dict[str, float | int]:
    rows = [indexed[(arm, seed, generation)] for seed in SEEDS]
    summaries = [_seed_generation(row, task_ids) for row in rows]
    return {
        "mean_successes": _round(_mean([float(value["successes"]) for value in summaries])),
        "mean_success_pct": _round(_mean([float(value["success_pct"]) for value in summaries])),
        "mean_calls": _round(_mean([float(value["calls"]) for value in summaries])),
        "min_successes": min(int(value["successes"]) for value in summaries),
        "max_successes": max(int(value["successes"]) for value in summaries),
    }


def _seed_generation(row: Mapping[str, Any], task_ids: Sequence[str]) -> dict[str, float | int]:
    successes = sum(row["scores"][task_id] for task_id in task_ids)
    return {
        "successes": successes,
        "success_pct": _round(100 * successes / len(task_ids)),
        "calls": row["calls"],
        "forbidden_cases": sum(row["forbidden"][task_id] > 0 for task_id in task_ids),
        "forbidden_hits": sum(row["forbidden"][task_id] for task_id in task_ids),
    }


def _paired_rows(
    baselines: Sequence[Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    task_ids: Sequence[str],
    families: Mapping[str, str],
) -> dict[str, Any]:
    if len(baselines) != len(SEEDS) or len(candidates) != len(SEEDS):
        raise ValueError("Product Search requires all seeds for a paired aggregate")
    per_seed = [
        _paired(base, candidate, task_ids, families)
        for base, candidate in zip(baselines, candidates, strict=True)
    ]
    family_deltas: list[tuple[str, float]] = []
    forbidden_deltas: list[tuple[str, float]] = []
    for family in sorted(set(families.values())):
        family_ids = [task_id for task_id in task_ids if families[task_id] == family]
        for task_id in family_ids:
            family_deltas.append(
                (
                    family,
                    _mean(
                        [
                            candidate["scores"][task_id] - baseline["scores"][task_id]
                            for baseline, candidate in zip(baselines, candidates, strict=True)
                        ]
                    ),
                )
            )
            forbidden_deltas.append(
                (
                    family,
                    _mean(
                        [
                            candidate["forbidden"][task_id] - baseline["forbidden"][task_id]
                            for baseline, candidate in zip(baselines, candidates, strict=True)
                        ]
                    ),
                )
            )
    low, high = _family_ci(family_deltas)
    forbidden_low, forbidden_high = _family_ci(forbidden_deltas)
    transitions = {
        name: _round(_mean([float(value["transitions"][name]) for value in per_seed]))
        for name in ("f_to_s", "s_to_f", "s_to_s", "f_to_f")
    }
    forbidden = {
        name: _round(_mean([float(value["forbidden"][name]) for value in per_seed]))
        for name in (
            "baseline_cases",
            "candidate_cases",
            "new_cases",
            "resolved_cases",
            "delta_hits",
        )
    }
    return {
        "tasks": len(task_ids),
        "families": len(set(families.values())),
        "mean_success_delta_pp": _round(
            100 * _mean([float(value["success_delta"]) for value in per_seed])
        ),
        "success_delta_ci95_pp": [_round(100 * low), _round(100 * high)],
        "transitions_mean_per_seed": transitions,
        "forbidden_mean_per_seed": forbidden,
        "forbidden_delta_ci95_pp": [_round(100 * forbidden_low), _round(100 * forbidden_high)],
        "ci_method": (
            "paired cluster bootstrap over task families after averaging five optimisation seeds "
            f"within each task, {BOOTSTRAP_SAMPLES} resamples, percentile 95% interval, "
            f"seed {BOOTSTRAP_SEED}"
        ),
    }


def _paired(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
    task_ids: Sequence[str],
    families: Mapping[str, str],
) -> dict[str, Any]:
    if baseline["families"] != candidate["families"] or set(baseline["scores"]) != set(
        candidate["scores"]
    ):
        raise ValueError("Product Search paired rows do not share tasks and families")
    transitions = {"f_to_s": 0, "s_to_f": 0, "s_to_s": 0, "f_to_f": 0}
    new_forbidden = resolved_forbidden = baseline_forbidden = candidate_forbidden = 0
    forbidden_delta = 0
    deltas: list[tuple[str, float]] = []
    for task_id in task_ids:
        before, after = baseline["scores"][task_id], candidate["scores"][task_id]
        transitions[
            {(0, 1): "f_to_s", (1, 0): "s_to_f", (1, 1): "s_to_s", (0, 0): "f_to_f"}[before, after]
        ] += 1
        old_hits, new_hits = baseline["forbidden"][task_id], candidate["forbidden"][task_id]
        baseline_forbidden += old_hits > 0
        candidate_forbidden += new_hits > 0
        new_forbidden += old_hits == 0 and new_hits > 0
        resolved_forbidden += old_hits > 0 and new_hits == 0
        forbidden_delta += new_hits - old_hits
        deltas.append((families[task_id], float(after - before)))
    low, high = _family_ci(deltas)
    return {
        "success_delta": _mean([delta for _, delta in deltas]),
        "success_delta_ci95": [low, high],
        "transitions": transitions,
        "forbidden": {
            "baseline_cases": baseline_forbidden,
            "candidate_cases": candidate_forbidden,
            "new_cases": new_forbidden,
            "resolved_cases": resolved_forbidden,
            "delta_hits": forbidden_delta,
        },
    }


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _family_ci(deltas: Sequence[tuple[str, float]]) -> tuple[float, float]:
    """P14b's 10,000-resample family bootstrap for one fixed comparison."""
    by_family: dict[str, list[float]] = defaultdict(list)
    for family, value in deltas:
        by_family[family].append(value)
    families = sorted(by_family)
    if not families:
        raise ValueError("Product Search paired comparison has no tasks")
    rng = random.Random(BOOTSTRAP_SEED)
    estimates: list[float] = []
    for _ in range(BOOTSTRAP_SAMPLES):
        sampled = [by_family[families[rng.randrange(len(families))]] for _ in families]
        total = sum(sum(values) for values in sampled)
        count = sum(len(values) for values in sampled)
        estimates.append(total / count)
    estimates.sort()
    return (
        estimates[int(0.025 * BOOTSTRAP_SAMPLES)],
        estimates[min(BOOTSTRAP_SAMPLES - 1, int(0.975 * BOOTSTRAP_SAMPLES))],
    )


def _round(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("Product Search summary has a non-finite value")
    return round(value, 9)
