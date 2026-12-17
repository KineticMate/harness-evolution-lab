import json
from datetime import date

import pytest

from hel.core.util import canonical_json, sha256_text
from hel.studies.model_signoff import export, signoff


def attest(report, decision="ABSTAIN", reviewer="owner"):
    return signoff(
        report,
        expected_sha=sha256_text(canonical_json(report)),
        decision=decision,
        reviewer=reviewer,
        reviewed_on=date(2026, 12, 16),
        rationale="Insufficient evidence",
    )


def test_review_does_not_authorize_execution(tmp_path):
    report = dict(schema="model-archive-v1", recommendation="ABSTAIN", cells={"a": 12})
    signed = attest(report)
    with pytest.raises(ValueError):
        attest(report, decision="a")
    with pytest.raises(ValueError):
        attest(report, reviewer=" ")
    out = tmp_path / "review.json"
    with pytest.raises(ValueError, match="changed"):
        export(out, {**report, "cells": {"a": 13}}, signed)
    with pytest.raises(ValueError, match="metadata"):
        export(out, report, {**signed, "deployment_authorized": True})
    export(out, report, signed)
    assert json.loads(out.read_text())["live_spend_authorized"] is False
    with pytest.raises(FileExistsError):
        export(out, report, signed)


def test_prospective_recommendation_requires_eligible_winner():
    report = dict(
        schema="model-review-v1",
        review_status="unsigned",
        deployment_authorized=False,
        offline_only=True,
        noise_cleared=True,
        calibration_passed=True,
        synthetic_card_fields={"a": []},
        decision=dict(recommendation="a", disqualifications={"a": []}),
    )
    assert attest(report, "a")["recommendation"] == "a"
    for extra in [
        dict(noise_cleared=False),
        dict(calibration_passed=False),
        dict(synthetic_card_fields={"a": ["effort"]}),
        dict(decision=dict(recommendation="a", disqualifications={"a": ["unsafe"]})),
    ]:
        with pytest.raises(ValueError, match="Ineligible"):
            attest({**report, **extra}, "a")
