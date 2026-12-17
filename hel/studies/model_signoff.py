"""Record a separate human review of a particular immutable P10 report."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from hel.core.util import canonical_json, sha256_text


def signoff(
    report: dict[str, Any],
    *,
    expected_sha: str,
    decision: str,
    reviewer: str,
    reviewed_on: date,
    rationale: str,
) -> dict[str, Any]:
    """Bind the reviewer attestation to the previously reviewed canonical report.

    The caller supplies the review record. A checksum detects report drift but
    does not authenticate a user or grant authority to deploy a model.
    """
    digest = sha256_text(canonical_json(report))
    if digest != expected_sha:
        raise ValueError("Report changed after review")
    if not reviewer.strip() or not rationale.strip() or not decision.strip():
        raise ValueError("A named reviewer, decision and rationale are required")
    if report.get("schema") == "model-archive-v1":
        if report.get("recommendation") != "ABSTAIN" or decision != "ABSTAIN":
            raise ValueError("Historical results can only support abstention")
    elif report.get("schema") == "model-review-v1":
        if (
            report.get("review_status") != "unsigned"
            or report.get("deployment_authorized") is not False
            or report.get("offline_only") is not True
        ):
            raise ValueError("Expected an unsigned offline recommendation")
        actual = report["decision"]["recommendation"]
        if actual is not None and (
            report.get("noise_cleared") is not True
            or report.get("calibration_passed") is not True
            or not report.get("synthetic_card_fields")
            or any(report["synthetic_card_fields"].values())
            or report["decision"]["disqualifications"].get(actual) not in ([], ())
        ):
            raise ValueError("Ineligible evidence for model selection")
        if decision != ("ABSTAIN" if actual is None else actual):
            raise ValueError("Reviewer decision differs from the study")
    else:
        raise ValueError("Unrecognized report")
    return dict(
        schema="model-signoff-v1",
        report_sha256=digest,
        source_schema=report["schema"],
        recommendation=decision,
        reviewer=reviewer.strip(),
        reviewed_on=reviewed_on.isoformat(),
        rationale=rationale.strip(),
        review_status="accepted",
        deployment_authorized=False,
        live_spend_authorized=False,
    )


def export(path: Path, report: dict[str, Any], record: dict[str, Any]) -> None:
    verified = signoff(
        report,
        expected_sha=record["report_sha256"],
        decision=record["recommendation"],
        reviewer=record["reviewer"],
        reviewed_on=date.fromisoformat(record["reviewed_on"]),
        rationale=record["rationale"],
    )
    if canonical_json(record) != canonical_json(verified):
        raise ValueError("Review metadata mismatch")
    with path.open("x", encoding="utf-8") as handle:
        json.dump(verified, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
