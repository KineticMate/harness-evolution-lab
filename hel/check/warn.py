"""What the user should know next to the verdict (ADR-0021). Nothing here can change it."""

from __future__ import annotations

from typing import Any, NamedTuple

from hel.check.copies import shown_name
from hel.check.cost import USD, units, usd
from hel.check.judge import Interval, OldAndNew, compare, last_pairs
from hel.check.runner import RunRecord, equal
from hel.check.settings import Settings, Task
from hel.evaluation.statistics import cluster_bootstrap_ci

MS = 1000
# HEL sees the end of a run up to this much too late, so it cannot compare shorter times.
TIME_STEP_S = 0.05
CATEGORY_GROUPS = 3  # with fewer, one lost run already puts the whole interval below zero


class _Averages(NamedTuple):
    """Of each version, over all pairs of runs in which both have the number and an answer."""

    pairs: int
    old: float
    new: float
    interval: Interval  # of the increase
    clearly_higher: bool  # by at least 10%


class _Category(NamedTuple):
    """The pairs of runs with a result in one category of tasks."""

    name: str
    runs: int  # of each version, without those that have no grade
    old_correct: int
    new_correct: int
    interval: Interval | None  # None when too few different tasks have a result


def warnings_after(
    tasks: list[Task], records: list[RunRecord], settings: Settings
) -> tuple[dict[str, Any], list[str]]:
    """What to add to the report, and the warnings."""
    group = {task.id: task.group for task in tasks}
    pairs = last_pairs(records)
    answered = [
        (group[old.task], old, new) for old, new in pairs if old.status == new.status == "answered"
    ]
    cost = _averages(
        [(name, units(old.cost_usd), units(new.cost_usd)) for name, old, new in answered], USD
    )
    time = _averages(
        [(name, round(old.seconds * MS), round(new.seconds * MS)) for name, old, new in answered],
        MS,
    )
    warnings = _time_limit(pairs, settings)
    if cost and cost.clearly_higher:
        old, new = (usd(round(average * USD)) for average in (cost.old, cost.new))
        warnings.append(
            f"The new version costs more: {new} for each run on average, before {old} "
            f"({cost.pairs} of {len(pairs)} pairs of runs, those with two answers and two costs). "
            "Decide whether the edit is worth it."
        )
    if time and time.clearly_higher and time.new - time.old > TIME_STEP_S:
        warnings.append(
            f"The new version is slower: {time.new:.2f} s for each run on average, before "
            f"{time.old:.2f} s ({time.pairs} pairs of runs with two answers). Decide whether the "
            "people who wait for an answer can accept that."
        )
    categories = _categories(tasks, pairs)
    for name, runs, old_correct, new_correct, interval in categories:
        if interval and interval[1] < 0:
            warnings.append(
                f"The new version has fewer correct answers in the category {shown_name(name)}: "
                f"{new_correct} of {runs} runs, before {old_correct} of {runs}. The verdict is "
                "about all tasks together, so look at the tasks of this category before you keep "
                "the edit."
            )
    same = sum(_same_run(old, new) for _, old, new in answered)
    if 10 * same >= 9 * len(pairs):
        warnings.append(
            f"Both versions gave the same answer in {same} of {len(pairs)} pairs of runs. Perhaps "
            "the edit never took effect, or it touches only a few tasks. Check that the agent uses "
            "what you changed."
        )
    steady = _tasks_with_same_repeats(tasks, pairs)
    if steady == len(tasks):
        warnings.append(
            "Every repeat of every task gave the same answer, in both versions. More runs would "
            "cost money and show nothing new, but more different tasks help. A cache of the agent "
            "or of its provider can be the reason."
        )
    numbers: dict[str, Any] = {
        "old": {"average_cost_usd": cost and cost.old, "average_seconds": time and time.old},
        "new": {"average_cost_usd": cost and cost.new, "average_seconds": time and time.new},
        "pairs_with_two_answers": len(answered),
        "pairs_with_two_costs": cost.pairs if cost else 0,
        "cost_interval_usd": cost and cost.interval,
        "seconds_interval": time and time.interval,
        "categories": [category._asdict() for category in categories],
        "pairs_with_same_answer": same,
        "tasks_with_same_repeats": steady,
    }
    return numbers, warnings


def _time_limit(pairs: list[OldAndNew], settings: Settings) -> list[str]:
    """A run that HEL ended counts as a mistake of the agent, but the limit or a busy computer can
    be the reason. A pair with a service failure does not count for the verdict, so not here."""
    counted = [pair for pair in pairs if "service_failure" not in (pair[0].status, pair[1].status)]
    old = sum(run.status == "timeout" for run, _ in counted)
    new = sum(run.status == "timeout" for _, run in counted)
    if not old + new:
        return []
    warning = (
        f"The time limit of {settings.timeout_s:g} s ended {old + new} of {2 * len(counted)} runs "
        f"({old} of the old version, {new} of the new one). They count as failed. If the agent "
        "needs more time, raise `timeout_s` in hel.yaml."
    )
    if settings.parallel > 1:
        warning += (
            f" If tasks at the same time slow each other down, lower `parallel`, now "
            f"{settings.parallel}."
        )
    return [warning]


def _averages(values: list[tuple[str, int | None, int | None]], unit: int) -> _Averages | None:
    """The values are whole numbers of a small unit, as for the verdict."""
    both = [(name, old, new) for name, old, new in values if old is not None and new is not None]
    if not both:
        return None
    low, high = cluster_bootstrap_ci([(name, float(new - old)) for name, old, new in both])
    before, after = sum(old for _, old, _ in both), sum(new for _, _, new in both)
    return _Averages(
        len(both),
        before / len(both) / unit,
        after / len(both) / unit,
        (low / unit, high / unit),
        10 * after >= 11 * before and low > 0,
    )


def _categories(tasks: list[Task], pairs: list[OldAndNew]) -> list[_Category]:
    categories = []
    for name in dict.fromkeys(task.category for task in tasks if task.category is not None):
        group = {task.id: task.group for task in tasks if task.category == name}
        inside = [
            (compare(group[old.task], old, new), old, new)
            for old, new in pairs
            if old.task in group
        ]
        known = [(pair, old, new) for pair, old, new in inside if pair.known is not None]
        changes = [(pair.group, float(pair.known or 0)) for pair, _, _ in known]
        categories.append(
            _Category(
                name,
                sum(old.passed is not None for _, old, _ in known),
                sum(bool(old.passed) for _, old, _ in known),
                sum(bool(new.passed) for _, _, new in known),
                cluster_bootstrap_ci(changes) if len(dict(changes)) >= CATEGORY_GROUPS else None,
            )
        )
    return categories


def _same_run(one: RunRecord, other: RunRecord) -> bool:
    """The same answer and grade. A scorer can also judge what a run left behind."""
    same_grade = one.passed == other.passed and set(one.broken_rules) == set(other.broken_rules)
    return same_grade and equal(one.output, other.output)


def _tasks_with_same_repeats(tasks: list[Task], pairs: list[OldAndNew]) -> int | None:
    """Tasks for which all runs of each version were the same. None with one run for each task."""
    if len(pairs) < 2 * len(tasks):
        return None
    changing = set()
    first: dict[tuple[str, str], RunRecord] = {}
    for run in (run for pair in pairs for run in pair):
        before = first.setdefault((run.task, run.version), run)
        if run.status != "answered" or not _same_run(run, before):
            changing.add(run.task)
    return len(tasks) - len(changing)
