"""Opt-in DEV screening. Only the full HEL gates can select a winner."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from hel.core.types import ScoredRun
from hel.core.util import short_id
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate
from hel.evolution.patcher import Candidate


@dataclass(frozen=True)
class Screening:
    strategy: Literal["full", "predicted", "random", "staged"] = "full"
    keep: int = 2
    seed: int = 0
    bridge_size: int | None = None

    def __post_init__(self) -> None:
        if self.strategy not in ("full", "predicted", "random", "staged") or self.keep < 1:
            raise ValueError("Invalid screening strategy or survivor count")


def _sample_order(baseline: list[ScoredRun], seed: int) -> list[ScoredRun]:
    """Visit each family once before repeats, alternating failures and controls."""

    def key(row: ScoredRun) -> str:
        return short_id("task", str(seed), row.task.id)

    families: dict[str, int] = {}
    buckets: dict[tuple[int, bool], list[ScoredRun]] = {}
    for row in sorted(baseline, key=key):
        family = row.task.family_id
        index = families.get(family, 0)
        families[family] = index + 1
        buckets.setdefault((index, row.score.success), []).append(row)
    result = []
    for i in range(max(families.values(), default=0)):
        failures = buckets.get((i, False), [])
        controls = buckets.get((i, True), [])
        while failures or controls:
            for group in (failures, controls):
                if group:
                    result.append(group.pop())
    return result


def screen(
    config: Screening,
    candidates: list[Candidate],
    dev: Dataset,
    baseline: list[ScoredRun],
    *,
    replay: Callable[[str, list[str]], int] | None = None,
    bridge_size: int | None = None,
) -> tuple[set[str], dict[str, Any]]:
    if dev.split != "dev":
        raise ValueError("Screening requires DEV")
    pool = {c.proposal.proposal_id: c for c in candidates if c.ok}
    ids = list(pool)
    stages: list[dict[str, Any]] = []
    cells = 0
    if config.strategy == "predicted":
        ids = sorted(ids, key=lambda p: (-pool[p].proposal.predicted_effect.expected_delta_pp, p))[
            : config.keep
        ]
    elif config.strategy == "random":
        ids = sorted(ids, key=lambda p: short_id("choice", str(config.seed), p))[: config.keep]
    elif config.strategy == "staged" and len(dev.tasks) >= 20:
        order = _sample_order(baseline, config.seed)
        previous = 0
        bridge = bridge_size if bridge_size is not None else config.bridge_size
        if bridge is None:
            bridge = len(order) // 2
        if not len(order) // 5 < bridge < len(order):
            raise ValueError("Bridge sample must lie between first stage and full DEV")
        for size, width in ((len(order) // 5, config.keep + 1), (bridge, config.keep)):
            if len(ids) <= width:
                continue
            sample = order[:size]
            scores = {}
            for pid in ids:
                if replay is not None:
                    scores[pid] = replay(pid, [row.task.id for row in sample])
                    continue
                harness = pool[pid].harness
                assert harness is not None
                runs = evaluate(harness, dev, [row.task for row in sample])
                scores[pid] = sum(
                    int(r.score.success) - int(b.score.success)
                    for r, b in zip(runs, sample, strict=True)
                )
            cells += (size - previous) * len(ids)
            previous = size
            ids = sorted(ids, key=lambda p: (-scores[p], p))[:width]
            stages.append(
                {"task_ids": [r.task.id for r in sample], "net_wins": scores, "kept": ids}
            )
        cells -= previous * len(ids)  # counted below in the full DEV evaluation
    return set(ids), {
        "validated": list(pool),
        "kept": ids,
        "stages": stages,
        "candidate_task_pairs": cells + len(ids) * len(dev.tasks),
    }
