"""Focused integrity tests for the independent WANDS intents regrader."""

from __future__ import annotations

import json

import pytest
import yaml

from hel.adapters.search.policies import RETRIEVAL
from hel.core.harness import compute_sha
from hel.core.types import Task
from scripts import intents_audit


def _task(task_id: str, family: str, category: str, groups: list[list[str]]) -> Task:
    return Task(
        id=task_id,
        family_id=family,
        category=category,
        split="dev",
        dataset_version="test",
        query=task_id,
        relevant_groups=groups,
        pass_threshold=1,
    )


def _panels(name: str) -> list[Task]:
    panels = {
        "final": [
            _task("l0", "f0", "list", [["a"], ["b"], ["c"]]),
            _task("q0", "f0", "single", [["a"]]),
        ],
        "original": [_task("l0", "f0", "list", [["a"], ["b"], ["c"]])],
        "all": [_task("q0", "f0", "single", [["a"]]), _task("q1", "s1", "single", [])],
        "fresh": [_task("l0", "f0", "list", [["a"], ["b"], ["c"]])],
    }
    return panels[name]


def _write_artifact(tmp_path, *, omit: bool = False, bad_hash: bool = False) -> None:
    locked = [
        {
            "arm": arm,
            "seed": seed,
            "g": generation,
            "sha": f"{arm}-{seed}-{generation}",
            "step": "test",
            "dev": 0,
            "charge": 0,
            "approved": f"approved-{arm}-{seed}-{generation}",
        }
        for arm in intents_audit.ARMS
        for seed in intents_audit.SEEDS
        for generation in intents_audit.GENERATIONS
    ]
    references = {"hybrid_g5": [f"reference-{seed}" for seed in intents_audit.SEEDS]}
    shas = {row[field] for row in locked for field in ("sha", "approved")} | set(
        references["hybrid_g5"]
    )
    raw_policies = {
        sha: {"harness.yaml": sha, RETRIEVAL: yaml.safe_dump({"execution": {"split": "clauses"}})}
        for sha in shas
    }
    remap = {old: compute_sha(files) for old, files in raw_policies.items()}
    policies = {remap[old]: files for old, files in raw_policies.items()}
    for row in locked:
        row["sha"] = remap[row["sha"]]
        row["approved"] = remap[row["approved"]]
    references = {name: [remap[sha] for sha in hashes] for name, hashes in references.items()}
    if bad_hash:
        policies["wrong"] = policies.pop(next(iter(policies)))
    (tmp_path / "locked.json").write_text(json.dumps(locked))
    (tmp_path / "references.json").write_text(json.dumps(references))
    (tmp_path / "policies.json").write_text(json.dumps(policies))
    rows = []
    for sha in policies:
        for panel in intents_audit.PANELS:
            for task in _panels(panel):
                rows.append(
                    {
                        "panel": panel,
                        "id": task.id,
                        "sha": sha,
                        "pools": [["a", "b", "c"]],
                        "top": ["a", "b", "c"],
                    }
                )
    if omit:
        rows.pop()
    (tmp_path / "rankings.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")


def test_audit_regrades_complete_locked_matrix(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(intents_audit, "load_panel", _panels)
    monkeypatch.setattr(intents_audit, "style", lambda _: "plain")
    monkeypatch.setattr(
        intents_audit,
        "_tasks",
        lambda: {name: {task.id: task for task in _panels(name)} for name in intents_audit.PANELS},
    )
    monkeypatch.setattr(intents_audit, "_bootstrap", lambda *_: {"families": 60})
    _write_artifact(tmp_path)
    result = intents_audit.audit(tmp_path)
    assert result["locked_checkpoints"] == 150
    assert result["by_sha"]
    assert set(result["intervals"]["hybrid_g5_vs"]) == {"current_g1", "gear_g5", "ablation_g5"}
    metrics = next(iter(result["by_sha"].values()))["fresh"]
    assert metrics["list_complete"] == 1
    assert metrics["list_lines"] == 3
    assert metrics["list_calls"] == 1 and metrics["multi"] == 0
    assert metrics["styles"]["plain"] == {"complete": 1, "list_calls": 1, "multi": 0}
    assert set(result["intervals"]["arms_vs_fixed_g5"]) == {
        "adaptive",
        "gear",
        "current",
        "ablation",
    }
    assert (tmp_path / "audit.json").is_file()


def test_audit_refuses_missing_ranking(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(intents_audit, "load_panel", _panels)
    monkeypatch.setattr(
        intents_audit,
        "_tasks",
        lambda: {name: {task.id: task for task in _panels(name)} for name in intents_audit.PANELS},
    )
    _write_artifact(tmp_path, omit=True)
    with pytest.raises(intents_audit.AuditError, match="missing rankings"):
        intents_audit.audit(tmp_path)


def test_audit_refuses_policy_hash_mismatch(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(intents_audit, "load_panel", _panels)
    monkeypatch.setattr(
        intents_audit,
        "_tasks",
        lambda: {name: {task.id: task for task in _panels(name)} for name in intents_audit.PANELS},
    )
    _write_artifact(tmp_path, bad_hash=True)
    with pytest.raises(intents_audit.AuditError, match="policy ledger differs|policy hash"):
        intents_audit.audit(tmp_path)


def test_fixed_reference_can_reuse_policy_across_seed_positions(tmp_path):
    p = tmp_path / "references.json"
    hashes = ["a"] * len(intents_audit.SEEDS)
    p.write_text(json.dumps({"fixed": hashes}))
    assert intents_audit._references(p)["fixed"] == tuple(hashes)
    p.write_text(json.dumps({"fixed": hashes[:-1]}))
    with pytest.raises(intents_audit.AuditError, match="seed coverage"):
        intents_audit._references(p)
