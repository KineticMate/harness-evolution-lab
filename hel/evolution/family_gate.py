"""Conservative promotion of deterministic search edits on exposed DEV families."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256

from hel.core.types import Task
from hel.evolution.repair_verifier import _grade, coverage_delta

Rankings = Mapping[str, list[str]]


def family_folds(tasks: Sequence[Task], count: int = 5) -> dict[str, int]:
    """Assign whole intents, independent of input order, wording, or scores."""
    families = {t.family_id for t in tasks}
    if not 2 <= count <= len(families):
        raise ValueError("invalid number of folds")
    ordered = sorted(families, key=lambda f: sha256(f.encode()).digest())
    return {f: i % count for i, f in enumerate(ordered)}


@dataclass(frozen=True)
class Review:
    accepted: bool
    reasons: tuple[str, ...]
    family_net: dict[str, int]
    worst_leave_one_out: int
    violations: dict[str, list[str]]
    lost_relevant_ids: int


def review_change(
    anchors: Sequence[Task],
    validation: Sequence[Task],
    previous: Rankings,
    proposed: Rankings,
) -> Review:
    """Veto any harm on either panel. Only independent validation families vote.

    The caller must pass complete rankings for exactly these two panels.
    A paired loss counts even if another query from that family improves.
    """
    tasks = [*anchors, *validation]
    ids = {t.id for t in tasks}
    families = {t.family_id for t in validation}
    if (
        not anchors
        or len(families) < 2
        or families.intersection(t.family_id for t in anchors)
        or len(ids) != len(tasks)
        or set(previous) != ids
        or set(proposed) != ids
    ):
        raise ValueError("incomplete or overlapping family panels")
    net = Counter(dict.fromkeys(sorted(families), 0))
    harms: dict[str, list[str]] = {}
    lost_ids = 0
    for t in tasks:
        if t.split != "dev" or not t.family_id or not t.relevant_groups or t.checks or t.world:
            raise ValueError("expected search DEV judgments")
        a, b = previous[t.id], proposed[t.id]
        if any(len(r) > 5 or len(r) != len(set(r)) for r in (a, b)):
            raise ValueError("invalid top five")
        old, _, forbidden = _grade(t, a)
        new, _, blocked = _grade(t, b)
        diff = coverage_delta(t, a, b)
        lost_ids += len(diff["lost_relevant"])
        if t.family_id in families:
            net[t.family_id] += new - old
        for reason, condition in (
            ("regression", old > new),
            ("lost_group", bool(diff["lost_groups"])),
            ("new_forbidden", bool(blocked - forbidden)),
            ("new_empty", diff["new_empty"]),
        ):
            if condition:
                harms.setdefault(reason, []).append(t.id)
    worst = sum(net.values()) - max(net.values())
    reasons = sorted(harms)
    if sum(value > 0 for value in net.values()) < 2 or worst <= 0:
        reasons.append("insufficient_family_support")
    return Review(not reasons, tuple(reasons), dict(net), worst, harms, lost_ids)
