"""P14.1 protocol locks. They never install or run the upstream engine."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

import hel.studies.gear_comparison as comparison
from hel.studies.gear_comparison import (
    Budget,
    ComparisonRequest,
    ModelPin,
    ProtocolError,
    admission,
    freeze,
    tree_sha256,
    verify,
)
from hel.studies.gear_offline import freeze_public

ROOT = Path(__file__).resolve().parents[1]


def reviewed_request() -> ComparisonRequest:
    payload = json.loads((ROOT / "docs/research/p14-offline-v1/request.json").read_text())
    payload["optimizer"] = ModelPin(**payload["optimizer"])
    payload["executor"] = ModelPin(**payload["executor"])
    payload["budget"] = Budget(**payload["budget"])
    for key in ("hel_scope", "seeds", "allowed_mutations", "secondary_metrics"):
        payload[key] = tuple(payload[key])
    return ComparisonRequest(**payload)


@pytest.fixture(autouse=True)
def freeze_reviewed_head(monkeypatch: pytest.MonkeyPatch):
    """The checked-in protocol intentionally stays tied to its reviewed HEAD."""
    monkeypatch.setattr(comparison, "_head_revision", lambda _root: reviewed_request().hel_revision)


def test_reviewed_public_dev_protocol_is_hashed_and_pending_independent_review():
    frozen = freeze_public(reviewed_request(), ROOT)

    assert frozen.protocol_sha256
    assert admission(frozen, ROOT) == (False, "OFFLINE_DRY_RUN_PENDING_INDEPENDENT_REVIEW")
    verify(frozen, ROOT)


def test_protocol_refuses_tampered_frozen_hashes_or_protocol():
    frozen = freeze_public(reviewed_request(), ROOT)
    with pytest.raises(ProtocolError, match="scope"):
        verify(replace(frozen, hel_files=()), ROOT)
    with pytest.raises(ProtocolError, match="checksum"):
        verify(replace(frozen, protocol_sha256="0" * 64), ROOT)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"gear_revision": "8" * 40}, "Gear"),
        ({"hel_revision": "8" * 40}, "HEAD"),
        ({"hel_scope": (".env",)}, "HEL scope"),
        ({"hel_scope": ("hel/evaluation/selection.py",)}, "credentials, selection or sealed"),
        ({"hel_scope": ("hel/evaluation/runner.py",) * 2}, "duplicates"),
        ({"evaluation_blocks_per_engine": 1}, "starting state and finalist"),
        ({"candidates_per_engine": 1}, "starting state and candidate"),
        ({"bootstrap_resamples": 9999}, "10000"),
        ({"confidence_level": float("nan")}, "confidence level"),
        ({"budget": Budget(0, 1800, 2, 467)}, "task-execution ceiling"),
    ],
)
def test_protocol_rejects_unmatched_scope_and_measurement_locks(change, message):
    with pytest.raises(ProtocolError, match=message):
        freeze(replace(reviewed_request(), **change), ROOT)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"shared_task_manifest_sha256": "0" * 64}, "manifest"),
        ({"shared_evaluator_revision": "0" * 64}, "evaluator"),
        ({"starting_harness_sha256": "0" * 64}, "harness"),
        ({"task_count": True}, "task count"),
        ({"minimum_detectable_gain_pp": float("nan")}, "minimum detectable gain"),
        ({"budget": Budget(float("nan"), 1800, 2, 468)}, "budget ceilings"),
        ({"allowed_mutations": ("two-edits",)}, "shared declarative"),
    ],
)
def test_protocol_rejects_placeholders_nonfinite_values_and_extra_mutations(change, message):
    with pytest.raises(ProtocolError, match=message):
        freeze(replace(reviewed_request(), **change), ROOT)


def test_tree_hash_refuses_a_symlink_and_sensitive_names(tmp_path: Path):
    safe = tmp_path / "safe"
    safe.mkdir()
    (safe / "input.txt").write_text("ok")
    assert tree_sha256(safe)
    linked = tmp_path / "linked"
    linked.symlink_to(safe, target_is_directory=True)
    with pytest.raises(ProtocolError, match="symlink"):
        tree_sha256(linked)
    sensitive = tmp_path / "sealed-input"
    sensitive.mkdir()
    (sensitive / "input.txt").write_text("no")
    with pytest.raises(ProtocolError, match="credentials, selection or sealed"):
        tree_sha256(sensitive)
