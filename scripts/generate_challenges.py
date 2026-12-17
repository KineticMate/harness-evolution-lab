"""Create a new, blocked P12 review bundle from DEV observations."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from hel.core.types import Task
from hel.core.util import read_json, write_json
from hel.evaluation.datasets import load_dataset, public_dir
from hel.studies.challenges import (
    FailureObservation,
    generate_contrastive_families,
    mine_dev_failure_seeds,
    verify_public_dev_provenance,
)


def _observations(payload: dict[str, Any]) -> list[FailureObservation]:
    rows = payload.get("observations")
    if not isinstance(rows, list):
        raise ValueError("input must contain an observations list")
    observations: list[FailureObservation] = []
    allowed_statuses = {"supported", "contradicted", "review", "not_applicable"}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each observation must be an object")
        action_passed = row.get("action_passed")
        source_is_public = row.get("source_is_public")
        status = row.get("reply_status")
        if type(action_passed) is not bool or type(source_is_public) is not bool:
            raise ValueError("action_passed and source_is_public must be booleans")
        if status not in allowed_statuses:
            raise ValueError("reply_status is invalid")
        try:
            task = Task.model_validate(row["task"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("observation task is invalid") from exc
        observations.append(
            FailureObservation(
                task=task,
                action_passed=action_passed,
                reply_status=status,
                source_is_public=source_is_public,
            )
        )
    return observations


def _authoritative_dev(path: Path) -> list[Task]:
    for name in ("orders-v1", "orders-v3"):
        expected = public_dir(name) / "dev.jsonl"
        if path.resolve() == expected and not expected.is_symlink():
            return load_dataset(name, "dev").tasks
    raise ValueError("Expected a manifest-verified public orders DEV split")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--public-dev-source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise ValueError("output must be new; challenge bundles are never overwritten")
    try:
        authoritative = _authoritative_dev(args.public_dev_source)
        observations = _observations(read_json(args.input))
        verify_public_dev_provenance(observations, authoritative)
        seeds = mine_dev_failure_seeds(observations)
        if not seeds:
            raise ValueError("No failures")
        cases = generate_contrastive_families(seeds)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        parser.error("Invalid public DEV source, observations or challenge families")
    args.output.mkdir(parents=True)
    write_json(
        args.output / "challenge-candidates.json",
        {
            "status": "requires independent human review before benchmark promotion",
            "source_scope": "public DEV observations only",
            "seeds": [seed.model_dump() for seed in seeds],
            "cases": [case.model_dump() for case in cases],
        },
    )
    (args.output / "REVIEW.md").write_text(
        "# P12 challenge candidates\n\n"
        "Status: **requires independent human review before benchmark promotion**.\n\n"
        "This is a new DEV-derived candidate bundle. It must not be added to SELECTION, "
        "SEALED evaluation, historical reports or deployment inputs.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
