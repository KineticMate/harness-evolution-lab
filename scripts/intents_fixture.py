"""Fresh evaluator-only WANDS list wording for the P13 follow-up.

The fixture derives its 60 list tasks from the fixed WANDS ``final`` panel.
Each list is rebuilt from the three corresponding single-query strings, so the
source item text is retained exactly while only the shopper's phrasing changes.
It intentionally has no scores, ranking logic, or training-panel interface.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache

from hel.core.types import Task

_PANEL = "fresh"
_STRATA = ("plain", "sentences", "hard")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _render(parts: tuple[str, str, str], stratum: str, offset: int) -> str:
    first, second, third = parts
    if stratum == "plain":
        # Deliberately only coordinating words separate the three intact parts.
        return f"{first} and {second} and {third}"
    if stratum == "sentences":
        templates = (
            "I'm shopping for {first}. I also need {second} and {third}.",
            "Could you help me find {first}? I need {second} and {third} too.",
            "I'm looking for {first}. Please include {second} and {third}.",
            "For my shopping list, I want {first}, {second}, and {third}.",
        )
        return templates[offset % len(templates)].format(first=first, second=second, third=third)
    if stratum == "hard":
        # These retain the parts but make at least one item boundary implicit.
        templates = (
            "Need {first} {second} and {third}",
            "Shopping for {first} {second} plus {third}",
            "Can I get {first} {second} with {third}",
            "Find {first} {second} also {third}",
        )
        return templates[offset % len(templates)].format(first=first, second=second, third=third)
    raise ValueError(f"unknown fresh wording stratum: {stratum}")


def _source() -> list[Task]:
    # Keep the data-dependent import lazy so source-free test collection works.
    from scripts.wands_fixture import load_panel as load_wands_panel

    return load_wands_panel("final")


@lru_cache(maxsize=1)
def _build() -> tuple[tuple[Task, ...], dict[str, str]]:
    lists: dict[str, Task] = {}
    singles: dict[str, list[Task]] = defaultdict(list)
    for task in _source():
        if task.category == "list":
            _check(task.family_id not in lists, "multiple final lists for a family")
            lists[task.family_id] = task
        elif task.category == "single":
            singles[task.family_id].append(task)
        else:
            raise ValueError(f"unexpected final task category: {task.category}")

    _check(len(lists) == 60, "expected 60 final WANDS list families")
    _check(set(lists) == set(singles), "final WANDS list/single family drift")
    _check(all(len(parts) == 3 for parts in singles.values()), "expected three singles per list")

    tasks: list[Task] = []
    labels: dict[str, str] = {}
    for offset, source in enumerate(lists.values()):
        stratum = _STRATA[offset // 20]
        parts = tuple(task.query for task in singles[source.family_id])
        _check(len(parts) == 3, "expected three source parts")
        query = _render(parts, stratum, offset)
        _check(query != source.query, "fresh wording unexpectedly matches source list")
        tasks.append(source.model_copy(update={"query": query}))
        labels[source.id] = stratum

    _check(
        len(tasks) == 60 and Counter(labels.values()) == Counter({s: 20 for s in _STRATA}),
        "fresh stratum drift",
    )
    _check(all(task.category == "list" for task in tasks), "fresh panel must contain lists only")
    _check(len({task.id for task in tasks}) == 60, "duplicate fresh task id")
    return tuple(tasks), labels


def load_panel(name: str) -> list[Task]:
    """Return the 60 fresh evaluator-only list tasks."""
    if name != _PANEL:
        raise ValueError(f"unknown fresh WANDS panel: {name}")
    tasks, _ = _build()
    return list(tasks)


def style(task_id: str) -> str:
    """Return only the broad audit stratum for a fresh list task."""
    _, labels = _build()
    try:
        return labels[task_id]
    except KeyError as error:
        raise ValueError(f"no fresh-list stratum for {task_id}") from error
