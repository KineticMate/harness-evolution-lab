"""Integrity checks for the evaluator-only fresh WANDS wording panel."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

import pytest

if not (Path(__file__).resolve().parents[1] / "artifacts/external/lists.json").exists():
    pytest.skip("prepare WANDS to run data integration checks", allow_module_level=True)

from scripts.intents_fixture import load_panel, style  # noqa: E402
from scripts.wands_fixture import load_panel as load_wands_panel  # noqa: E402


def _final_source() -> tuple[dict[str, object], dict[str, tuple[str, str, str]]]:
    lists: dict[str, object] = {}
    singles: dict[str, list[str]] = defaultdict(list)
    for task in load_wands_panel("final"):
        if task.category == "list":
            lists[task.family_id] = task
        elif task.category == "single":
            singles[task.family_id].append(task.query)
    assert set(lists) == set(singles)
    assert all(len(parts) == 3 for parts in singles.values())
    return lists, {family: tuple(parts) for family, parts in singles.items()}


def test_fresh_panel_has_only_sixty_lists_in_balanced_broad_strata() -> None:
    fresh = load_panel("fresh")
    assert len(fresh) == 60
    assert all(task.category == "list" for task in fresh)
    assert Counter(style(task.id) for task in fresh) == {
        "plain": 20,
        "sentences": 20,
        "hard": 20,
    }


def test_fresh_tasks_preserve_source_fields_and_all_three_verbatim_parts() -> None:
    source_lists, parts_by_family = _final_source()
    fresh = {task.id: task for task in load_panel("fresh")}
    assert set(fresh) == {task.id for task in source_lists.values()}
    for family, source in source_lists.items():
        task = fresh[source.id]
        assert task.model_dump(exclude={"query"}) == source.model_dump(exclude={"query"})
        assert task.query != source.query
        for part in parts_by_family[family]:
            assert part in task.query


def test_fresh_interface_fails_closed() -> None:
    with pytest.raises(ValueError, match="unknown fresh WANDS panel"):
        load_panel("final")
    with pytest.raises(ValueError, match="no fresh-list stratum"):
        style("q0")
