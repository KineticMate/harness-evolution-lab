"""Turn run records into a verdict (ADR-0021). No side effects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from hel.check.runner import RunRecord
from hel.check.settings import Task
from hel.evaluation.statistics import cluster_bootstrap_ci

MIN_GROUPS = 8
ENOUGH_GROUPS = 40
START_TASKS = 4
ERROR_LINES = 10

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


def too_few_tasks(tasks: list[Task]) -> str | None:
    """What is missing when these tasks cannot give a verdict."""
    groups = count_groups(tasks)
    if groups >= MIN_GROUPS:
        return None
    count = f"{len(tasks)} {'task' if len(tasks) == 1 else 'tasks'}"
    if groups < len(tasks):
        count += (
            f", but they count as {groups}, because tasks with the same input or the same `group` "
            "count once"
        )
    return (
        f"The task file has {count}. A verdict needs at least {MIN_GROUPS} different tasks, so add "
        f"{MIN_GROUPS - groups} or more."
    )


def start_problem(records: list[RunRecord]) -> str | None:
    """Why the first runs leave nothing to compare. A wrong answer is a valid answer."""
    problems = []
    for version in ("old", "new"):
        runs = [record for record in records if record.version == version]
        if any(run.status == "answered" for run in runs):
            continue
        count = len({run.task for run in runs})
        problem = (
            f"The {version} version does not start: it gave no valid answer on the first "
            f"{'task' if count == 1 else f'{count} tasks'}. Its last error: {runs[-1].error}"
        )
        problems.append("\n".join([problem, *runs[-1].stderr.splitlines()[-ERROR_LINES:]]))
    return "\n".join(problems) or None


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
    verdict, reason = _decide(tasks, low, high)
    return Judgement(verdict, reason, mean, low, high, changes)


def _decide(tasks: list[Task], low: float, high: float) -> tuple[Verdict, str]:
    if missing := too_few_tasks(tasks):
        return "NOT ENOUGH EVIDENCE", missing
    if high < 0:
        return "WORSE", "The whole interval of the difference is below zero."
    if low > 0:
        return "BETTER", "The whole interval of the difference is above zero."
    groups = count_groups(tasks)
    advice = (
        f"What helps is more different tasks: you have {groups}, and 20 to 40 is a good number."
    )
    if groups >= ENOUGH_GROUPS:
        advice = (
            f"You already have {groups} different tasks, so more tasks or more runs can only show "
            "a small effect."
        )
    return "NOT ENOUGH EVIDENCE", (
        f"The interval includes zero, so luck can explain the difference. {advice}"
    )
