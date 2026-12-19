"""Offline integrity checks for the WANDS fixture panels."""

from __future__ import annotations

from pathlib import Path

import pytest

if not (Path(__file__).resolve().parents[1] / "artifacts/external/lists.json").exists():
    pytest.skip("prepare WANDS to run data integration checks", allow_module_level=True)

from scripts.wands_fixture import load_panel, style  # noqa: E402


def test_panels_have_fixed_sizes_and_task_protocol() -> None:
    expected = {
        "discovery": 48,
        "train": 84,
        "final": 240,
        "original": 60,
        "singles": 102,
        "all": 480,
    }
    assert {name: len(load_panel(name)) for name in expected} == expected
    for name in expected:
        for task in load_panel(name):
            assert task.split == "dev"
            assert task.category in {"list", "single"}
            assert task.pass_threshold == 1


def test_allocated_triples_are_disjoint_and_guards_are_deterministic() -> None:
    panels = {name: load_panel(name) for name in ("discovery", "train", "final")}
    list_families = {
        name: {task.family_id for task in tasks if task.category == "list"}
        for name, tasks in panels.items()
    }
    assert len(list_families["discovery"]) == 24
    assert len(list_families["train"]) == 42
    assert len(list_families["final"]) == 60
    assert not (list_families["discovery"] & list_families["train"])
    assert not (list_families["discovery"] & list_families["final"])
    assert not (list_families["train"] & list_families["final"])
    for name in ("discovery", "train"):
        lists = {task.family_id: task for task in panels[name] if task.category == "list"}
        guards = {task.family_id: task for task in panels[name] if task.category == "single"}
        assert set(lists) == set(guards)
        for family, guard in guards.items():
            assert guard.relevant_groups == [lists[family].relevant_groups[0]]


def test_final_and_original_lists_match_targets_but_not_all_wording() -> None:
    final = {task.id: task for task in load_panel("final") if task.category == "list"}
    original = {task.id: task for task in load_panel("original")}
    assert set(final) == set(original)
    assert all(final[key].relevant_groups == original[key].relevant_groups for key in final)
    audit = [style(task_id) for task_id in final]
    assert len(audit) == 60
    assert len(set(audit)) == 3
    assert sum(final[key].query != original[key].query for key in final) == 60


def test_real_singles_preserve_only_their_available_exact_labels() -> None:
    singles = load_panel("singles")
    assert len(singles) == 102
    assert all(task.category == "single" for task in singles)
    assert sum(bool(task.relevant_groups) for task in singles) == 1
    assert sum(not task.relevant_groups for task in singles) == 101
    assert sum(task.id.startswith("q") for task in singles) == 102
    assert {task.family_id for task in singles} == {"s" + task.id[1:] for task in singles}


def test_all_exposes_every_real_query_with_no_synthetic_oracle() -> None:
    tasks = load_panel("all")
    assert len(tasks) == len({task.id for task in tasks}) == 480
    assert all(task.category == "single" for task in tasks)
    assert sum(not task.relevant_groups for task in tasks) == 101


def test_unknown_panel_or_non_final_style_fails_closed() -> None:
    with pytest.raises(ValueError, match="unknown WANDS panel"):
        load_panel("selection")
    with pytest.raises(ValueError, match="no final-list style"):
        style("q0")
