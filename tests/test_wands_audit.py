"""Focused tests for the offline WANDS regrader."""

from __future__ import annotations

import json

import pytest

from hel.core.types import Task
from scripts import wands_audit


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
    values = {
        "final": [
            _task("l0", "f0", "list", [["a"], ["b"], ["c"]]),
            _task("q0", "f0", "single", [["a"]]),
        ],
        "original": [_task("l0", "f0", "list", [["a"], ["b"], ["c"]])],
        "all": [_task("q0", "f0", "single", [["a"]]), _task("q1", "s1", "single", [])],
    }
    return values[name]


def _write_artifact(tmp_path, *, omit: bool = False) -> None:
    locked = [
        {
            "arm": arm,
            "seed": seed,
            "g": generation,
            "sha": f"{arm}-{seed}-{generation}",
            "approved": f"approved-{arm}-{seed}-{generation}",
        }
        for arm in wands_audit.ARMS
        for seed in wands_audit.SEEDS
        for generation in wands_audit.GENERATIONS
    ]
    (tmp_path / "locked.json").write_text(json.dumps(locked))
    rows = []
    for row in locked:
        for sha in (row["sha"], row["approved"]):
            for panel in wands_audit.PANELS:
                for task in _panels(panel):
                    rows.append(
                        {
                            "panel": panel,
                            "id": task.id,
                            "sha": sha,
                            "top": ["a", "b", "c"],
                            "pools": [["a", "b", "c"]],
                        }
                    )
    if omit:
        rows.pop()
    (tmp_path / "rankings.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")


def test_audit_regrades_complete_locked_matrix(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(wands_audit, "load_panel", _panels)
    monkeypatch.setattr(wands_audit, "style", lambda _: "audit-style")
    monkeypatch.setattr(wands_audit, "_bootstrap", lambda *_: {"families": 1})
    _write_artifact(tmp_path)
    result = wands_audit.audit(tmp_path)
    assert result["locked_checkpoints"] == 150
    assert result["unique_hashes"] == 300
    assert (tmp_path / "audit.json").is_file()
    final = result["checkpoints"][0]["panels"]["final"]
    assert final["list_complete"] == final["lists_3"] == 1
    assert final["singles_at5"] == 1
    assert final["style_breakdown"]["audit-style"]["complete"] == 1
    assert set(result["paired_bootstrap_g5_vs_fixed"]) == {"sha", "approved"}
    assert set(result["paired_bootstrap_g5_vs_fixed"]["sha"]) == {
        "current",
        "adaptive",
        "gear",
        "ablation",
    }
    assert set(result["paired_bootstrap_g5_current_vs_ablation"]) == {"sha", "approved"}


def test_bootstrap_uses_the_60_final_families_and_five_seed_means() -> None:
    family = {f"f{index}": index % 2 for index in range(60)}
    fixed = {seed: family for seed in wands_audit.SEEDS}
    candidate = {seed: {key: 1 for key in family} for seed in wands_audit.SEEDS}
    result = wands_audit._bootstrap(fixed, candidate)
    assert result["families"] == 60
    assert result["mean_delta_pp"] == 50.0


def test_audit_refuses_missing_ranking(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(wands_audit, "load_panel", _panels)
    monkeypatch.setattr(wands_audit, "style", lambda _: "audit-style")
    _write_artifact(tmp_path, omit=True)
    with pytest.raises(wands_audit.AuditError, match="missing rankings"):
        wands_audit.audit(tmp_path)
