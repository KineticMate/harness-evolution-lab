"""Cheap, DEV-only discovery screening before a full paired evaluation."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from hashlib import sha256

from hel.core.types import Task
from hel.evolution.execution_search import Probe, shortlist


def _digest(value: str) -> bytes:
    """A stable order which does not privilege a human-facing label."""

    return sha256(value.encode("utf-8")).digest()


def pilot(tasks: Sequence[Task], size: int = 6) -> list[Task]:
    """Choose complete paired DEV families for a low-cost discovery pass.

    A family is usable only when it has one list judgement and at least one single
    control.  Returning every task in selected families prevents a cheap probe from
    accidentally separating a list task from its controls.
    """

    if size < 1:
        raise ValueError("pilot size must be positive")

    families: dict[str, list[Task]] = defaultdict(list)
    ids: set[str] = set()
    for task in tasks:
        if task.split != "dev" or not task.id or not task.family_id:
            raise ValueError("pilot requires identified DEV tasks")
        if task.id in ids:
            raise ValueError("pilot requires distinct task ids")
        ids.add(task.id)
        families[task.family_id].append(task)

    valid: dict[str, list[Task]] = {}
    for family_id, members in families.items():
        categories = [task.category for task in members]
        if categories.count("list") != 1 or categories.count("single") < 1:
            raise ValueError("pilot requires list and single controls in every DEV family")
        valid[family_id] = members
    if len(valid) < size:
        raise ValueError("not enough complete DEV families for pilot")

    chosen = sorted(valid, key=_digest)[:size]
    # Hash ordering makes the result independent of incoming task and family label order.
    return [
        task
        for family_id in chosen
        for task in sorted(valid[family_id], key=lambda task: _digest(task.id))
    ]


def survivors(profiles: Mapping[str, Probe], seed: int, width: int = 8) -> list[str]:
    """Keep high-gain, outcome-diverse candidates from paired DEV probes."""

    return shortlist(profiles, seed, width)


def stop_reason(gains: Sequence[int], patience: int = 2) -> str | None:
    """Stop only after a full recent window contains no positive DEV gain."""

    if patience < 1:
        raise ValueError("patience must be positive")
    if any(not isinstance(gain, int) or isinstance(gain, bool) for gain in gains):
        raise ValueError("DEV gains must be integers")
    if len(gains) < patience:
        return None
    return "no_dev_improvement" if all(gain <= 0 for gain in gains[-patience:]) else None
