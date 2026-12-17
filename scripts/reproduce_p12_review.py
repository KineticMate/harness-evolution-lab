"""Reproduce the exact, human-reviewed P12 DEV freeze. Never approve new content."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path

from hel.core.util import read_json, sha256_file, write_json
from hel.studies.challenge_review import ReviewRecord, case_digest, freeze_manifest, write_freeze
from hel.studies.challenges import ChallengeCase

ROOT = Path(__file__).resolve().parents[1]


def reproduce(bundle: Path, destination: Path) -> None:
    approval = read_json(ROOT / "docs/research/p12-dev-approval.json")
    if approval["decision"] != "accept" or approval["bundle_sha256"] != sha256_file(bundle):
        raise ValueError("Bundle differs from the specific approved DEV version")
    reservations = ROOT / "tests/fixtures/p12-reservations.json"
    reserved = read_json(reservations)
    data = read_json(bundle)
    cases = [ChallengeCase(**row) for row in data["cases"]]
    if len(cases) != 288 or set(approval["rules"]) != {case.causal_field for case in cases}:
        raise ValueError("Review scope mismatch")
    reviews = [
        ReviewRecord(
            case.case_id,
            "accept",
            approval["reviewer"],
            approval["rules"][case.causal_field],
            case_digest(case),
        )
        for case in cases
    ]
    reserved_ids = [r["family_id"] for r in reserved]
    manifest = freeze_manifest(
        approval["version"],
        cases,
        reviews,
        fresh_family_reservations=reserved_ids,
        reserved_prompts=[r["prompt"] for r in reserved],
    )
    manifest.update(
        reviewed_on=approval["reviewed_on"],
        reservations_sha256=sha256_file(reservations),
        bundle_sha256=approval["bundle_sha256"],
        review_scope=approval["scope"],
    )
    write_freeze(destination, manifest)
    write_json(
        destination / "review-input.json",
        dict(
            cases=data["cases"],
            reviews=[asdict(r) for r in reviews],
            fresh_family_reservations=reserved_ids,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    reproduce(args.bundle, args.destination)
