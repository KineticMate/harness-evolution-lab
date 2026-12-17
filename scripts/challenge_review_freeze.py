"""Freeze explicitly human-reviewed P12 DEV candidates; never promote them."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from hel.core.util import read_json
from hel.studies.challenge_review import ReviewRecord, freeze_manifest, write_freeze
from hel.studies.challenges import ChallengeCase


def _rows(path: Path) -> tuple[list[ChallengeCase], list[ReviewRecord], list[str]]:
    payload: dict[str, Any] = read_json(path)
    return (
        [ChallengeCase(**row) for row in payload["cases"]],
        [ReviewRecord(**row) for row in payload["reviews"]],
        list(payload["fresh_family_reservations"]),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-input", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    cases, reviews, fresh = _rows(args.review_input)
    write_freeze(
        args.output, freeze_manifest(args.version, cases, reviews, fresh_family_reservations=fresh)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
