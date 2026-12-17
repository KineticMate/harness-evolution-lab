"""Run an offline three-arm shadow rehearsal over a reviewed P12 DEV bundle."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from hel.control.routing import RoutingDecision
from hel.core.util import read_json, sha256_file
from hel.studies.challenges import ChallengeCase
from hel.studies.routing import ShadowRow, build_dev_shadow, report_payload, summarize_shadow

REPO = Path(__file__).resolve().parents[1]
APPROVED_P12_MANIFEST = REPO / "docs/research/p12-dev-manifest.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Reviewed P12 candidate JSON bundle")
    parser.add_argument(
        "--reviewed-manifest",
        type=Path,
        required=False,
        help="P12 freeze manifest that attests the exact DEV bundle",
    )
    parser.add_argument("output", type=Path, help="report JSON path")
    args = parser.parse_args()
    raw = read_json(args.input)
    try:
        if args.reviewed_manifest is None:
            if not isinstance(raw, list):
                parser.error("Legacy input without --reviewed-manifest must be a JSON array")
            rows = tuple(
                ShadowRow(**{**row, "decision": RoutingDecision(**row["decision"])}) for row in raw
            )
            payload = summarize_shadow(rows).__dict__
        else:
            manifest = read_json(args.reviewed_manifest)
            if (
                not APPROVED_P12_MANIFEST.is_file()
                or sha256_file(args.reviewed_manifest) != sha256_file(APPROVED_P12_MANIFEST)
                or manifest.get("status") != "reviewed_dev_candidate_not_promoted"
                or manifest.get("split") != "dev"
                or manifest.get("bundle_sha256") != sha256_file(args.input)
            ):
                parser.error("Manifest does not attest this reviewed DEV-only bundle")
            if not isinstance(raw, dict) or not isinstance(raw.get("cases"), list):
                parser.error("Expected a P12 bundle with a cases array")
            cases = tuple(ChallengeCase(**case) for case in raw["cases"])
            payload = report_payload(build_dev_shadow(cases, source_sha256=sha256_file(args.input)))
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        parser.error(f"Invalid routing shadow input: {error}")
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, sort_keys=True)


if __name__ == "__main__":
    main()
