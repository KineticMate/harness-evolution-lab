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
TRY_AGAIN = "Run the check again when the service works."

Verdict = Literal["BETTER", "WORSE", "NOT ENOUGH EVIDENCE"]
Interval = tuple[float, float]
OldAndNew = tuple[RunRecord, RunRecord]


@dataclass(frozen=True)
class BrokenRule:
    """A critical rule, and in how many pairs of runs each version broke it."""

    name: str
    old: int
    new: int
    interval: Interval  # of the increase


@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    reason: str
    difference: float | None  # None when no pair has a result
    interval: Interval | None
    # Per task with a result: runs won minus runs lost by the new version.
    changes: dict[str, int]
    compared: list[RunRecord]  # the runs that the numbers above come from
    pairs: int
    missing: int  # pairs without a result, because of service failures
    rules: list[BrokenRule]
    deciding_rules: list[BrokenRule]  # those that ruled out BETTER or gave WORSE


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
        where = "on the first task" if count == 1 else f"on the first {count} tasks"
        failed = [run for run in runs if run.status != "service_failure"]
        if failed:
            problem = f"The {version} version does not start: it gave no valid answer {where}."
        else:
            problem = (
                f"A service that the {version} version needs is unavailable: every run {where} "
                f"ended with a service failure, also after one repeat. {TRY_AGAIN}"
            )
        last = (failed or runs)[-1]
        problems.append(f"{problem} Its last error: {last.error}")
        problems += last.stderr.splitlines()[-ERROR_LINES:]
    return "\n".join(problems) or None


def judge(tasks: list[Task], records: list[RunRecord]) -> Judgement:
    by_task: dict[tuple[str, int], dict[str, RunRecord]] = {}
    for record in records:
        # A repeated pair comes after its first attempt and replaces it.
        by_task.setdefault((record.task, record.repeat), {})[record.version] = record
    pairs = [(pair["old"], pair["new"]) for pair in by_task.values()]
    compared = [pair for pair in pairs if "service_failure" not in (pair[0].status, pair[1].status)]
    changes: dict[str, int] = {}
    for old, new in compared:
        changes[new.task] = changes.get(new.task, 0) + new.passed - old.passed
    interval = cluster_bootstrap_ci(_differences(tasks, compared)) if compared else None
    rules = _broken_rules(tasks, records, pairs)
    verdict, reason, deciding_rules = _decide(tasks, pairs, compared, interval, rules)
    return Judgement(
        verdict=verdict,
        reason=reason,
        difference=sum(changes.values()) / len(compared) if compared else None,
        interval=interval,
        changes=changes,
        compared=[run for pair in compared for run in pair],
        pairs=len(pairs),
        missing=len(pairs) - len(compared),
        rules=rules,
        deciding_rules=deciding_rules,
    )


def _differences(tasks: list[Task], pairs: list[OldAndNew]) -> list[tuple[str, float]]:
    """Whole numbers, one per pair of runs, with the group of the task.

    Averages of thirds do not add up to exactly zero, and the rounding error alone can lift the
    lower limit above zero.
    """
    group = {task.id: task.group for task in tasks}
    return [(group[new.task], float(new.passed - old.passed)) for old, new in pairs]


def _broken_rules(
    tasks: list[Task], records: list[RunRecord], pairs: list[OldAndNew]
) -> list[BrokenRule]:
    """Every pair counts, also one without a result, and so does each attempt: a rule that was
    broken stays broken. The rule with the largest increase comes first."""
    group = {task.id: task.group for task in tasks}
    broken = {
        (name, run.version, run.task, run.repeat) for run in records for name in run.broken_rules
    }
    rules = []
    for name in {name for name, *_ in broken}:
        old, new = (
            [(name, version, run.task, run.repeat) in broken for run, _ in pairs]
            for version in ("old", "new")
        )
        increase = [
            (group[run.task], float(after - before))
            for (run, _), before, after in zip(pairs, old, new, strict=True)
        ]
        rules.append(BrokenRule(name, sum(old), sum(new), cluster_bootstrap_ci(increase)))
    return sorted(rules, key=lambda rule: (rule.old - rule.new, rule.name))


def _decide(
    tasks: list[Task],
    pairs: list[OldAndNew],
    compared: list[OldAndNew],
    interval: Interval | None,
    rules: list[BrokenRule],
) -> tuple[Verdict, str, list[BrokenRule]]:
    """The verdict, its reason and the critical rules that decided it. The first rule that applies
    wins (ADR-0021)."""
    if too_few := too_few_tasks(tasks):
        return "NOT ENOUGH EVIDENCE", too_few, []
    # Whole numbers again: exactly 10% is still allowed.
    if interval is None or 10 * (len(pairs) - len(compared)) > len(pairs):
        reason = "More than 10% of the pairs of runs have no result, because of service failures."
        return "NOT ENOUGH EVIDENCE", f"{reason} {TRY_AGAIN}", []
    if clear := [rule for rule in rules if rule.interval[0] > 0]:
        reason = (
            "The new version breaks a critical rule in clearly more runs than the old one: the "
            "whole interval of the increase is above zero."
        )
        return "WORSE", reason, clear
    verdict, reason = _decide_by_success(tasks, pairs, compared, interval)
    more = [rule for rule in rules if rule.new > rule.old]
    if verdict == "BETTER" and more:
        reason = (
            f"{reason} But the new version broke a critical rule in more runs than the old one. "
            "More tasks or runs can show whether that was chance."
        )
        return "NOT ENOUGH EVIDENCE", reason, more
    return verdict, reason, []


def _decide_by_success(
    tasks: list[Task], pairs: list[OldAndNew], compared: list[OldAndNew], interval: Interval
) -> tuple[Verdict, str]:
    missing = len(pairs) - len(compared)
    verdict = _side(interval)
    if missing:
        groups = len({group for group, _ in _differences(tasks, compared)})
        if groups < MIN_GROUPS:
            return "NOT ENOUGH EVIDENCE", (
                f"Only {groups} different tasks have a result, because of service failures, and a "
                f"verdict needs at least {MIN_GROUPS}. {TRY_AGAIN}"
            )
        # The run with the service failure did not pass, so here it counts as a failed run.
        strict = _side(cluster_bootstrap_ci(_differences(tasks, pairs)))
        if strict != verdict:
            return "NOT ENOUGH EVIDENCE", (
                "The pairs of runs with a service failure decide the verdict: without them it is "
                f"{verdict}, and with each one counted as a failed run it is {strict}. "
                f"{TRY_AGAIN}"
            )
    if verdict == "WORSE":
        return verdict, "The whole interval of the difference is below zero."
    if verdict == "BETTER":
        return verdict, "The whole interval of the difference is above zero."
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


def _side(interval: Interval) -> Verdict:
    low, high = interval
    return "WORSE" if high < 0 else "BETTER" if low > 0 else "NOT ENOUGH EVIDENCE"
