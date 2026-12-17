#!/usr/bin/env python3
"""Create review-only orders regression candidates from a recorded DEV run."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from hel.adapters.orders.regressions import (
    RegressionError,
    assert_not_in_evaluation,
    deduplicate,
    derive,
    write_review_bundle,
)
from hel.core.adapter import get_adapter
from hel.core.util import repo_root
from hel.evaluation.datasets import load_dataset, sealed_dir
from hel.evaluation.runner import load_capsule, load_run, load_world
from hel.evaluation.scorers import score_run


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", required=True, help="recorded run ID from the selected DEV dataset"
    )
    parser.add_argument("--dataset", choices=["orders-v3"], default="orders-v3")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"run_[a-f0-9]{12}", args.run):
        parser.error("invalid run ID")
    destination = args.out.resolve()
    if any(
        destination.is_relative_to(path)
        for path in (repo_root() / "datasets", sealed_dir(args.dataset).parent)
    ):
        parser.error("review bundles cannot be written inside benchmark directories")
    if destination.exists():
        parser.error("choose a new directory so prior review evidence stays intact")
    dev = load_dataset(args.dataset, "dev")
    selection = load_dataset(args.dataset, "selection")
    run = load_run(args.run)
    source = next((task for task in dev.tasks if task.id == run.task_id), None)
    if source is None:
        raise RegressionError("run task is not in this dataset's DEV split")
    capsule = load_capsule(args.run)
    if (
        run.run_id != args.run
        or run.mode != "fresh"
        or capsule.run_id != args.run
        or capsule.trace_id != run.trace_id
        or capsule.task_input != source.to_input()
        or capsule.world != source.world
        or capsule.fixture_id != dev.dataset_id
        or capsule.fixture_sha != run.fixture_sha
        or capsule.harness_sha != run.harness_sha
    ):
        raise RegressionError("source capsule does not match the recorded DEV sample")
    if run.fixture_sha != get_adapter("orders").fixture_sha(dev.fixture_dir):
        raise RegressionError("run fixture does not match the selected dataset")
    if score_run(source, run).success:
        raise RegressionError("regression source must be a failed scored DEV run")
    world = load_world(args.run)
    if (
        run.world is None
        or source.world is None
        or world.get("initial") != source.world.state
        or world.get("final") != run.world.final_state
        or world.get("events") != run.world.events
        or len(world.get("checkpoints", [])) != run.tool_calls + 1
    ):
        raise RegressionError("incomplete or inconsistent world evidence")
    candidates = derive(
        source, source_run_id=run.run_id, source_checkpoint_count=len(world.get("checkpoints", []))
    )
    candidates, rejected = deduplicate(candidates)
    assert_not_in_evaluation(candidates, {"dev": dev.tasks, "selection": selection.tasks})
    write_review_bundle(args.out, candidates, rejected)
    print(f"Wrote {len(candidates)} review-only candidates to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
