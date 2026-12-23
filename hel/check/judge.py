"""Turn run records into a verdict (ADR-0021). No side effects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from hel.check.runner import RunRecord
from hel.check.settings import Task
from hel.evaluation.statistics import cluster_bootstrap_ci

MIN_GROUPS = 8

Verdict = Literal["BETTER", "WORSE", "NOT ENOUGH EVIDENCE"]


@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    reason: str
    mean: float
    low: float
    high: float
    changes: dict[str, int]  # per task: runs won minus runs lost by the new version


def count_groups(tasks: list[Task]) -> int:
    return len({task.group for task in tasks})


def judge(tasks: list[Task], records: list[RunRecord]) -> Judgement:
    group = {task.id: task.group for task in tasks}
    passed = {(r.task, r.repeat, r.version): r.passed for r in records}
    # Whole numbers, one per pair of runs. Averages of thirds do not add up to exactly zero,
    # and the rounding error alone can lift the lower limit above zero.
    differences: list[tuple[str, float]] = []
    changes = dict.fromkeys(group, 0)
    for (task, repeat, version), new in passed.items():
        if version == "new":
            difference = int(new) - int(passed[task, repeat, "old"])
            differences.append((group[task], float(difference)))
            changes[task] += difference
    low, high = cluster_bootstrap_ci(differences)
    mean = sum(difference for _, difference in differences) / len(differences)
    verdict, reason = _decide(count_groups(tasks), low, high)
    return Judgement(verdict, reason, mean, low, high, changes)


def _decide(groups: int, low: float, high: float) -> tuple[Verdict, str]:
    if groups < MIN_GROUPS:
        return "NOT ENOUGH EVIDENCE", (
            f"The task file has {groups} {'group' if groups == 1 else 'groups'} of tasks, and a "
            f"verdict needs at least {MIN_GROUPS}. Add {MIN_GROUPS - groups} or more different "
            "tasks."
        )
    if high < 0:
        return "WORSE", "The whole interval of the difference is below zero."
    if low > 0:
        return "BETTER", "The whole interval of the difference is above zero."
    return "NOT ENOUGH EVIDENCE", (
        "The interval includes zero, so luck can explain the difference. What helps is more "
        f"different tasks: you have {groups}, and 20 to 40 is a good number."
    )
