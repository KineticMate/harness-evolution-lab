from __future__ import annotations

import json
from dataclasses import replace

import pytest

from hel.runtime.operations.improvement import (
    BASE_CONFIGURATION_SHA256,
    DeclarativeChange,
    ImprovementCandidate,
    ImprovementContractError,
    candidate_from_data,
    replay_study,
    rollback_target,
    run_study,
    validate_candidate,
)


def candidate() -> ImprovementCandidate:
    report = run_study()
    value = report["candidate"]
    assert isinstance(value, dict)
    return ImprovementCandidate(
        candidate_id=str(value["candidate_id"]),
        version=str(value["version"]),
        parent_config_sha256=str(value["parent_config_sha256"]),
        baseline_evidence_sha256=str(value["baseline_evidence_sha256"]),
        rollback_config_sha256=str(value["rollback_config_sha256"]),
        predicted_verified_success_gain=float(value["predicted_verified_success_gain"]),
        affected_capabilities=tuple(value["affected_capabilities"]),
        changes=tuple(DeclarativeChange(**change) for change in value["changes"]),
    )


@pytest.mark.parametrize(
    "path,value",
    [
        ("runtime.loop", "raise RuntimeError()"),
        ("evaluators.score", "return 1"),
        ("prompts.policy", "import os"),
        ("prompts.policy", "$(curl example.invalid)"),
        ("tool_descriptions.ticket", "lambda: execute()"),
        ("prompts.policy", "arbitrary text"),
    ],
)
def test_disallowed_mutation_corpus(path: str, value: str) -> None:
    with pytest.raises(ImprovementContractError):
        DeclarativeChange(path, value)


def test_candidate_has_frozen_provenance_and_exact_rollback() -> None:
    report = run_study()
    item = candidate()

    assert report["mode"] == "dry_run"
    assert report["execution"] == {"candidate_executed": False, "promotion": "NO_CHANGE"}
    assert validate_candidate(item, baseline_sha256=str(report["baseline_evidence_sha256"])) is item
    rollback = rollback_target(item)
    assert rollback["sha256"] == BASE_CONFIGURATION_SHA256
    assert rollback["config"] is not rollback_target(item)["config"]


def test_unknown_parent_and_baseline_are_rejected() -> None:
    item = candidate()
    with pytest.raises(ImprovementContractError, match="parent"):
        validate_candidate(
            replace(item, parent_config_sha256="0" * 64),
            baseline_sha256=item.baseline_evidence_sha256,
        )
    with pytest.raises(ImprovementContractError, match="baseline"):
        validate_candidate(item, baseline_sha256="0" * 64)
    with pytest.raises(ImprovementContractError, match="capability"):
        replace(item, affected_capabilities=("delete_everything",))


def test_replay_rejects_altered_dry_run() -> None:
    report = run_study()
    assert replay_study(report) == report
    altered = {**report, "mode": "execute"}
    with pytest.raises(ValueError, match="checksum"):
        replay_study(altered)


def test_candidate_json_roundtrip_preserves_digest_and_tuples() -> None:
    item = candidate()
    restored = candidate_from_data(json.loads(json.dumps(item.data())))
    assert restored == item
    assert restored.sha256 == item.sha256
