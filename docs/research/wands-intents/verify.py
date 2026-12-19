"""Check the checked-in WANDS intents report without rerunning its search study.

This validates the published aggregates, not the original WANDS ranking ledger.
The study runner and independent grader are required to regrade that ledger.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

ARMS = ("fixed", "current", "adaptive", "gear", "ablation")
GENERATIONS = tuple(range(6))
SEEDS = (11, 29, 47, 71, 97)
ROWS = 60
STYLES = ("plain", "sentences", "hard")


class VerificationError(ValueError):
    """Raised when checked-in public aggregates disagree."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def _read(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    _require(isinstance(value, dict), f"{path.name} must contain an object")
    return value


def _number(row: dict[str, str], key: str) -> float:
    try:
        value = float(row[key])
    except (KeyError, ValueError) as error:
        raise VerificationError(f"invalid {key} in results.csv") from error
    _require(value >= 0, f"negative {key} in results.csv")
    return value


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    required = {
        "arm",
        "seed",
        "g",
        "sha",
        "approved",
        "list_complete",
        "approved_complete",
    }
    _require(bool(rows) and required <= set(rows[0]), "results.csv columns drift")
    for row in rows:
        _require(row["arm"] in ARMS, "unknown arm")
        _require(int(row["seed"]) in SEEDS and int(row["g"]) in GENERATIONS, "matrix drift")
        _require(bool(row["sha"]) and bool(row["approved"]), "empty policy hash")
        _require(_number(row, "list_complete") <= ROWS, "list score exceeds denominator")
        _require(_number(row, "approved_complete") <= ROWS, "approved score exceeds denominator")
    expected = {
        (arm, seed, generation) for arm in ARMS for seed in SEEDS for generation in GENERATIONS
    }
    observed = {(row["arm"], int(row["seed"]), int(row["g"])) for row in rows}
    _require(len(rows) == len(expected) and observed == expected, "incomplete checkpoint matrix")
    _require(len(observed) == len(rows), "duplicate checkpoint")
    return rows


def _close(actual: float, expected: float, label: str) -> None:
    _require(abs(actual - expected) < 1e-9, f"summary drift for {label}")


def _paired(directory: Path, summary: dict, curves: dict[str, list[float]]) -> None:
    with (directory / "paired.csv").open(encoding="utf-8", newline="") as stream:
        pairs = list(csv.DictReader(stream))
    _require([int(r["family"]) for r in pairs] == list(range(1, ROWS + 1)), "family drift")
    expected = {arm: curve[-1] for arm, curve in curves.items()}
    expected["prior"] = summary["references"]["prior"]["list_complete"]
    expected["current_g1"] = curves["current"][1]
    for arm, total in expected.items():
        counts = [int(row[arm]) for row in pairs]
        _require(all(0 <= n <= len(SEEDS) for n in counts), "invalid paired count")
        _close(sum(counts) / len(SEEDS), total, f"paired {arm}")

    intervals = summary["intervals"]
    comparisons = {
        "ablation": intervals["hybrid_g5_vs"]["ablation_g5"],
        "current_g1": intervals["hybrid_g5_vs"]["current_g1"],
        "gear": intervals["hybrid_g5_vs"]["gear_g5"],
        "prior": intervals["references_vs_checkpoints"]["prior"]["current_g5"],
    }
    for control, record in comparisons.items():
        # A family contributes one paired difference averaged over the same five seeds.
        deltas = [int(r["current"]) - int(r[control]) for r in pairs]
        rng = random.Random(1729)
        draws = sorted(sum(rng.choices(deltas, k=ROWS)) for _ in range(10_000))
        scale = 100 / (ROWS * len(SEEDS))
        _require(record["families"] == ROWS, "paired denominator drift")
        _close(record["mean_delta_pp"], round(sum(deltas) * scale, 6), control)
        bounds = [round(draws[k] * scale, 6) for k in (249, 9749)]
        _require(record["ci95_pp"] == bounds, f"paired interval drift for {control}")


def verify(directory: Path) -> dict[str, list[float]]:
    """Verify public files and return mean raw scores by arm and generation."""

    rows = _rows(directory / "results.csv")
    summary = _read(directory / "summary.json")
    replay = _read(directory / "replay-check.json")
    segments = _read(directory / "segments.json")

    _require(summary.get("checkpoints") == len(rows), "summary checkpoint count drift")
    _require(set(summary.get("curves", {})) == set(ARMS), "summary arms drift")
    _require(set(summary.get("budgets", {})) == set(ARMS), "summary budget arms drift")
    _require(set(summary.get("reviews", {})) == set(ARMS), "review arms drift")
    _require(
        set(summary.get("references", {})) >= {"prior", "intent-4-round_robin"},
        "missing controls",
    )

    grouped: dict[tuple[str, int], list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        grouped[row["arm"], int(row["g"])].append(row)
    curves: dict[str, list[float]] = {}
    for arm in ARMS:
        curve = []
        reported = summary["curves"][arm]
        _require(len(reported) == len(GENERATIONS), f"summary generation count for {arm}")
        for generation in GENERATIONS:
            checkpoints = grouped[arm, generation]
            _require(len(checkpoints) == len(SEEDS), f"seed coverage for {arm} G{generation}")
            raw = mean(_number(row, "list_complete") for row in checkpoints)
            approved = mean(_number(row, "approved_complete") for row in checkpoints)
            report = reported[generation]
            _require(report.get("g") == generation, f"summary generation label for {arm}")
            _close(float(report["list_complete"]), raw, f"{arm} G{generation} raw")
            _close(float(report["approved_complete"]), approved, f"{arm} G{generation} approved")
            curve.append(raw)
        curves[arm] = curve

    _paired(directory, summary, curves)
    _require(len({r["approved"] for r in rows}) == 1, "approved policy changed")
    _require(all(int(r["approved_complete"]) == 1 for r in rows), "unexpected approved result")
    with (directory / "reviews.csv").open(encoding="utf-8", newline="") as stream:
        decisions = list(csv.DictReader(stream))
    keys = ("arm", "seed", "g", "sha")
    changes = [r for r in rows if r["step"] not in {"start", "carry", "retain"}]
    _require(
        Counter(tuple(r[k] for k in keys) for r in decisions)
        == Counter(tuple(r[k] for k in keys) for r in changes),
        "review checkpoint drift",
    )
    for arm, review in summary["reviews"].items():
        checks = [r for r in decisions if r["arm"] == arm]
        reasons = Counter(reason for r in checks for reason in r["reasons"].split())
        _require(review["reviewed"] == len(checks) and review["accepted"] == 0, "review drift")
        _require(review["reasons"] == dict(reasons), "review reasons drift")
        for row in checks:
            lost = int(row["requests_losing_group"]) > 0
            _require(lost == ("lost_group" in row["reasons"].split()), "lost group drift")
    _require(replay.get("policies", 0) > 0, "missing replay policy count")
    _require(replay.get("rankings") == replay["policies"] * 840, "replay ranking count drift")
    _require(
        replay.get("uncached") == replay["policies"] * len(STYLES),
        "uncached replay count drift",
    )
    _require(replay.get("common", 0) > 0, "missing historical overlap")

    _require(set(segments) == {"intent_3", "intent_4"}, "segment strategy drift")
    for strategy in segments.values():
        _require(set(strategy) == {"all", *STYLES}, "segment strata drift")
        _require(strategy["all"]["lists"] == ROWS, "segment denominator drift")
        _require(
            sum(strategy[name]["lists"] for name in STYLES) == ROWS,
            "segment strata total drift",
        )
        for values in strategy.values():
            _require(
                0 <= values["ordered_intact"] <= values["three_parts"] <= values["lists"],
                "invalid segment counts",
            )

    return curves


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).parent)
    args = parser.parse_args()
    curves = verify(args.directory)
    for arm in ARMS:
        values = " ".join(f"G{g}={score:g}/60" for g, score in enumerate(curves[arm]))
        print(f"{arm:8} {values}")
    print("WANDS aggregates, review counts and four paired intervals agree")


if __name__ == "__main__":
    main()
