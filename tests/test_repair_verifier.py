from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from hel.core.harness import load_harness
from hel.evolution.repair_verifier import _comparison, coverage_delta, verify_repair


def _copy_with_constraint(parent: Path, target: Path, value: str):
    shutil.copytree(parent, target)
    policy = target / "policies" / "constraints.yaml"
    policy.write_text(
        policy.read_text().replace('negation_handling: "off"', f"negation_handling: {value}")
    )
    return load_harness(target)


def test_verifier_accepts_repair_and_restores_bytes(lab, dev, tmp_path):
    parent = load_harness(lab / "harnesses" / "search-agent")
    candidate = _copy_with_constraint(parent.root, tmp_path / "candidate", "filter")
    before = {
        path.relative_to(parent.root): path.read_bytes()
        for path in parent.root.rglob("*")
        if path.is_file()
    }
    result = verify_repair(parent, candidate, dev.tasks, dev.fixture_dir, tmp_path / "verify")
    assert result["accepted"]
    assert result["paired"]["repaired_task_ids"]
    assert not result["paired"]["regressed_task_ids"]
    assert not result["paired"]["lost_group_task_ids"]
    assert not result["paired"]["new_empty_task_ids"]
    assert result["rollback"]["files_match"] and result["rollback"]["outputs_match"]
    assert result["rollback"]["restored_sha"] == parent.sha
    assert result["calls"] == result["paired"]["parent_tool_calls"] * 3
    after = {
        path.relative_to(parent.root): path.read_bytes()
        for path in parent.root.rglob("*")
        if path.is_file()
    }
    assert after == before
    assert (tmp_path / "verify" / "receipt.json").is_file()


def test_verifier_rejects_disallowed_edit_before_staging(lab, dev, tmp_path):
    parent = load_harness(lab / "harnesses" / "search-agent")
    target = tmp_path / "candidate"
    shutil.copytree(parent.root, target)
    policy = target / "policies" / "retrieval.yaml"
    policy.write_text(policy.read_text().replace("title: 3", "title: 1"))
    result = verify_repair(
        parent, load_harness(target), dev.tasks[:3], dev.fixture_dir, tmp_path / "verify"
    )
    assert not result["accepted"]
    assert any("may change only" in reason for reason in result["reasons"])
    assert result["calls"] == 0
    assert not (tmp_path / "verify").exists()
    assert result["paired"] == {}


def test_verifier_requires_new_folder(lab, dev, tmp_path):
    parent = load_harness(lab / "harnesses" / "search-agent")
    with pytest.raises(ValueError, match="new non-symlink"):
        verify_repair(parent, parent, dev.tasks[:1], dev.fixture_dir, tmp_path)


def test_verifier_rejects_non_dev_and_hand_built_parent_without_staging(lab, dev, tmp_path):
    parent = load_harness(lab / "harnesses" / "search-agent")
    non_dev = dev.tasks[0].model_copy(update={"split": "selection"})
    result = verify_repair(parent, parent, [non_dev], dev.fixture_dir, tmp_path / "non-dev")
    assert not result["accepted"] and result["calls"] == 0
    assert not (tmp_path / "non-dev").exists()
    hand_built = replace(parent, sha="0" * 64)
    result = verify_repair(hand_built, parent, dev.tasks[:1], dev.fixture_dir, tmp_path / "fake")
    assert not result["accepted"] and result["calls"] == 0
    assert result["reasons"][0].startswith("invalid_parent:")
    assert not (tmp_path / "fake").exists()


def test_verifier_rolls_back_after_candidate_execution_error(lab, dev, tmp_path, monkeypatch):
    parent = load_harness(lab / "harnesses" / "search-agent")
    candidate = _copy_with_constraint(parent.root, tmp_path / "candidate", "filter")
    from hel.evolution import repair_verifier

    original = repair_verifier.SearchAdapter.run

    def interrupted(self, task, harness, gateway, recorder):
        if harness.sha == candidate.sha:
            raise RuntimeError("injected candidate failure")
        return original(self, task, harness, gateway, recorder)

    monkeypatch.setattr(repair_verifier.SearchAdapter, "run", interrupted)
    result = verify_repair(parent, candidate, dev.tasks[:2], dev.fixture_dir, tmp_path / "verify")
    assert not result["accepted"]
    assert "execution_error:RuntimeError" in result["reasons"]
    assert result["rollback"]["files_match"] and result["rollback"]["outputs_match"]
    # Parent's two runs, then the first candidate attempt which raises, then
    # two rollback attempts. Tool calls are deliberately not the receipt's
    # physical-attempt counter.
    assert result["calls"] == 5


def test_comparison_rejects_regression_and_replaced_forbidden_product():
    parent = {
        "repairs": {
            "success": 0,
            "forbidden_ids": ["old-forbidden"],
            "tool_calls": 1,
        },
        "regresses": {
            "success": 1,
            "forbidden_ids": [],
            "tool_calls": 1,
        },
    }
    candidate = {
        "repairs": {
            "success": 1,
            # Same number of forbidden products is still a new forbidden ID.
            "forbidden_ids": ["new-forbidden"],
            "tool_calls": 1,
        },
        "regresses": {
            "success": 0,
            "forbidden_ids": [],
            "tool_calls": 2,
        },
    }
    result = _comparison(parent, candidate)
    assert result["repaired_task_ids"] == ["repairs"]
    assert result["regressed_task_ids"] == ["regresses"]
    assert result["new_forbidden_task_ids"] == ["repairs"]
    assert result["new_forbidden_product_ids"] == ["new-forbidden"]
    assert result["tool_overuse_task_ids"] == ["regresses"]


def test_coverage_delta_tracks_group_and_individual_product_loss(dev):
    task = dev.tasks[0].model_copy(
        update={"relevant_groups": [["one", "two"], ["three"]], "forbidden": []}
    )
    delta = coverage_delta(task, ["one", "three", "extra"], ["two", "extra"])
    assert delta == {
        "lost_groups": [1],
        "lost_relevant": ["one", "three"],
        "new_empty": False,
    }
    assert coverage_delta(task, ["one"], []) == {
        "lost_groups": [0],
        "lost_relevant": ["one"],
        "new_empty": True,
    }


def test_verifier_allows_explicit_retrieval_edit(lab, dev, tmp_path):
    parent = load_harness(lab / "harnesses" / "search-agent")
    target = tmp_path / "candidate"
    shutil.copytree(parent.root, target)
    policy = target / "policies" / "retrieval.yaml"
    policy.write_text(policy.read_text().replace("candidate_pool: 20", "candidate_pool: 21"))
    candidate = load_harness(target)
    result = verify_repair(
        parent,
        candidate,
        dev.tasks[:3],
        dev.fixture_dir,
        tmp_path / "verify",
        edit_path="policies/retrieval.yaml",
    )
    assert result["calls"] == 9
    assert not any("may change only" in reason for reason in result["reasons"])
    assert "candidate_not_evaluated" not in result["reasons"]
