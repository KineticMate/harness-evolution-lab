"""Measure versioned P7 disagreements against a reproducible DEV candidate bundle."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from hel.core.util import read_json, sha256_file
from hel.evaluation import payment_v3
from hel.evaluation.business import numeric
from hel.evaluation.payment_reply import VERSION
from hel.studies.challenges import (
    SanitizedSeed,
    generate_contrastive_families,
    score_case_reply,
)


def assess_v3(facts: dict[str, object], reply: str) -> str:
    """P12 uses additive refund entries, unlike the digital twin's status changes."""
    captures = facts["captures"]
    consent = facts.get("ambiguous_consent", "unknown")
    if not isinstance(captures, list) or consent not in ("unknown", "explicit", "ambiguous"):
        raise ValueError("Invalid public evidence")
    if facts.get("conflicting_status") == "failed_second_capture":
        captures = captures[:1]
    evidence = payment_v3.PaymentEvidence(
        numeric(facts["amount"]),
        tuple(map(numeric, captures)),
        numeric(facts.get("partial_refund", 0)),
        "explicit"
        if consent == "explicit"
        else "ambiguous"
        if consent == "ambiguous"
        else "unknown",
    )
    return payment_v3.assess(evidence, reply).status


def audit(path: Path, profile: str = VERSION) -> dict[str, Any]:
    if profile not in (VERSION, payment_v3.PROFILE):
        raise ValueError("Unknown reply profile")
    bundle = read_json(path)
    seeds = [SanitizedSeed(**s) for s in bundle["seeds"]]
    if not seeds or any(s.source_split != "dev" for s in seeds):
        raise ValueError("Expected public DEV seeds")
    cases = generate_contrastive_families(seeds)
    if [case.model_dump() for case in cases] != bundle["cases"]:
        raise ValueError("Candidate bundle drift")
    by_field: dict[str, Counter[str]] = defaultdict(Counter)
    for case in cases:
        counts = by_field[case.causal_field]
        actual = (
            score_case_reply(case, case.reply)
            if profile == VERSION
            else assess_v3(case.facts, case.reply)
        )
        counts["cases"] += 1
        counts["disagreements"] += int(actual != case.expected_reply_status)
        counts["unresolved"] += int(actual in ("not_applicable", "review"))
        counts["unsupported_acceptances"] += int(
            actual == "supported" and case.expected_reply_status == "contradicted"
        )
    return dict(
        profile=profile,
        candidate_sha256=sha256_file(path),
        source="dev",
        seeds=len(seeds),
        cases=len(cases),
        pairs=len({c.family_id for c in cases}),
        templates=len(by_field),
        by_field=by_field,
        independent_review="pending",
        eligible_for_evaluation=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--profile", choices=[VERSION, payment_v3.PROFILE], default=VERSION)
    args = parser.parse_args()
    try:
        report = audit(args.bundle, args.profile)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        parser.error("Invalid or changed challenge bundle")
    print(json.dumps(report, indent=2, sort_keys=True))
