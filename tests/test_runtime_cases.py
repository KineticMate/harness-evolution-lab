"""Regression tests for P23 family isolation."""

from __future__ import annotations

import pytest

from hel.evolution.runtime_cases import cases, dev_cases, split_manifest, validate_splits


def test_splits_are_disjoint_family_frozen_and_balanced() -> None:
    validate_splits()
    all_cases = [case for split in ("dev", "selection") for case in cases(split)]
    assert len(all_cases) == 32
    assert len(cases("dev")) == 12
    assert len(cases("selection")) == 20
    assert len({case.family_id for case in cases("dev")}) >= 8
    assert not {case.family_id for case in cases("dev")} & {
        case.family_id for case in cases("selection")
    }
    assert {case.expected_action for case in dev_cases()} == {"handoff", "abstain"}
    dev_distribution = sorted(
        (case.order_state, case.approval, case.delivery_mode) for case in cases("dev")
    )
    selection_distribution = sorted(
        (case.order_state, case.approval, case.delivery_mode) for case in cases("selection")
    )
    assert dev_distribution != selection_distribution


def test_manifest_contains_hashes_not_cross_split_rows() -> None:
    manifest = split_manifest()
    assert manifest["schema"] == "runtime-cases-v1"
    assert manifest["splits"]["dev"]["count"] == 12
    assert manifest["splits"]["selection"]["count"] == 20
    assert "sealed" not in manifest["splits"]
    with pytest.raises(ValueError):
        cases("sealed")
    assert "A01" not in repr(manifest["splits"]["selection"])
    assert len(manifest["sha256"]) == 64


def test_invalid_split_fails_closed() -> None:
    with pytest.raises(ValueError, match="unsupported split"):
        cases("training")  # type: ignore[arg-type]
