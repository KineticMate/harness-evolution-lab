#!/usr/bin/env python3
"""Read recorded A/A samples, without executing an agent or calling a provider."""

from __future__ import annotations

import argparse
import json
import os
import sys
from itertools import combinations
from pathlib import Path


def integers(value: str) -> list[int]:
    try:
        result = [int(item) for item in value.split(",")]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected comma-separated integers") from exc
    if not result:
        raise argparse.ArgumentTypeError("expected at least one integer")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, default=Path("artifacts"))
    parser.add_argument("--harness-sha", required=True)
    parser.add_argument("--dataset", default="search-v2")
    parser.add_argument("--split", choices=["dev", "selection"], default="dev")
    parser.add_argument("--sample-repeats", type=integers, required=True)
    parser.add_argument("--compare-repeats", type=integers, default=[1, 3])
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--six-pass-audit",
        action="store_true",
        help="also check all 20 ordered 3 vs 3 partitions of six passes",
    )
    args = parser.parse_args()
    os.environ["HEL_ARTIFACTS"] = str(args.artifacts.resolve())
    repo = Path(__file__).resolve().parents[1]
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))

    # Imports follow HEL_ARTIFACTS assignment because load_run resolves it dynamically.
    from hel.control.policy import load_gate
    from hel.core.harness import load_harness
    from hel.evaluation.datasets import load_dataset
    from hel.evaluation.noise import calibrate_sample_pool, load_archived_samples

    harness = load_harness(args.artifacts / "harnesses" / args.harness_sha)
    dataset = load_dataset(args.dataset, args.split)
    samples = load_archived_samples(harness, dataset, args.sample_repeats)
    result = calibrate_sample_pool(
        harness, dataset, samples, load_gate(), repeat_counts=tuple(args.compare_repeats)
    )
    payload = {
        "source": "archived_raw_runs",
        "sample_repeats": args.sample_repeats,
        "calibrations": {
            str(count): calibration.to_dict() for count, calibration in result.items()
        },
    }
    if args.six_pass_audit:
        if len(samples) != 6:
            parser.error("--six-pass-audit requires exactly six passes")
        from hel.evaluation.compare import build_report
        from hel.evolution.selection import constraint_violations

        gate = load_gate().selection
        partitions = []
        for left in combinations(range(6), 3):
            a = [samples[i] for i in left]
            b = [sample for i, sample in enumerate(samples) if i not in left]
            report = build_report(a, b, dataset, deterministic=False)
            partitions.append(
                {
                    "left": [args.sample_repeats[i] for i in left],
                    "violations": constraint_violations(report, gate),
                }
            )
        payload["six_pass_audit"] = {
            "partitions": partitions,
            "rejected": sum(bool(p["violations"]) for p in partitions),
            "unstable_tasks": sum(
                len({r.score.success for r in task_runs}) > 1
                for task_runs in zip(*samples, strict=True)
            ),
            "comparison_api_equivalent_usd": round(
                sum(r.run.cost_units for sample in samples for r in sample), 6
            ),
        }
    print(json.dumps(payload, indent=2, sort_keys=True))
    if args.out:
        args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
