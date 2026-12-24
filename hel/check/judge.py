"""Turn run records into a verdict (ADR-0021). No side effects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NamedTuple

from hel.check.runner import RunRecord, equal
from hel.check.settings import Task
from hel.evaluation.statistics import cluster_bootstrap_ci

MIN_GROUPS = 8
ENOUGH_GROUPS = 40
START_TASKS = 4
ERROR_LINES = 10
TRY_AGAIN = "Run the check again when the service works."
MORE_BROKEN = (
    "the new version broke a critical rule in more runs than the old one. More tasks or runs can "
    "show whether that was chance."
)

Verdict = Literal["BETTER", "WORSE", "NOT ENOUGH EVIDENCE"]
Reading = Literal["known", "best", "worst"]
Interval = tuple[float, float]
OldAndNew = tuple[RunRecord, RunRecord]


@dataclass(frozen=True)
class BrokenRule:
    """A critical rule, and in how many pairs of runs each version broke it."""

    name: str
    old: int
    new: int
    interval: Interval  # of the increase


class _Pair(NamedTuple):
    """The difference between the two runs of a pair: 1 when only the new one is correct, -1 when
    only the old one is.

    Always whole numbers. Averages of thirds do not add up to exactly zero, and the rounding error
    alone can lift the lower limit above zero.
    """

    group: str
    known: int | None  # None for a missing pair
    # With each missing grade in favour of the new version, and with each one against it. A service
    # failure is a failed run in both.
    best: int
    worst: int
    service_failed: bool
    same_without_grade: bool

    @property
    def ungraded(self) -> bool:
        return self.best != self.worst

    def graded(self, value: int) -> _Pair:
        """The same pair if its answers had the grades that give this difference."""
        known = None if self.service_failed else value
        return self._replace(known=known, best=value, worst=value)


@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    reason: str
    difference: float | None  # None when no pair has a result
    interval: Interval | None
    # Per task with a result: runs won minus runs lost by the new version.
    changes: dict[str, int]
    # The last run of each version in every pair. A graded run next to a service failure does not
    # count, and is not here.
    counted: list[RunRecord]
    pairs: int
    missing: int  # pairs without a result
    causes: str  # why they have none
    same_without_grade: int  # pairs with the same answer twice, so no grade is needed
    rules: list[BrokenRule]
    deciding_rules: list[BrokenRule]  # those that ruled out BETTER or gave WORSE
    to_grade: list[str]  # tasks with a missing grade, when grades can still change the verdict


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


def last_pairs(records: list[RunRecord]) -> list[OldAndNew]:
    by_task: dict[tuple[str, int], dict[str, RunRecord]] = {}
    for record in records:
        # A repeated pair comes after its first attempt and replaces it.
        by_task.setdefault((record.task, record.repeat), {})[record.version] = record
    return [(pair["old"], pair["new"]) for pair in by_task.values()]


def judge(tasks: list[Task], records: list[RunRecord]) -> Judgement:
    runs = last_pairs(records)
    group = {task.id: task.group for task in tasks}
    pairs = [compare(group[new.task], old, new) for old, new in runs]
    changes: dict[str, int] = {}
    for (_, new), pair in zip(runs, pairs, strict=True):
        if pair.known is not None:
            changes[new.task] = changes.get(new.task, 0) + pair.known
    rules = _broken_rules(tasks, records, runs)
    known = [pair.known for pair in pairs if pair.known is not None]
    ungraded = {new.task for (_, new), pair in zip(runs, pairs, strict=True) if pair.ungraded}
    to_grade = [task.id for task in tasks if task.id in ungraded]
    ruling_out: list[BrokenRule] = []
    if to_grade:
        # All other grades give a result between these two.
        best = _decide(tasks, [pair.graded(pair.best) for pair in pairs], rules)
        worst = _decide(tasks, [pair.graded(pair.worst) for pair in pairs], rules)
        if best[0] == worst[0] == "NOT ENOUGH EVIDENCE":
            to_grade, ruling_out = [], best[2]
    answers = [run for both in runs for run in both if run.status == "answered"]
    no_grade = bool(answers) and all(run.passed is None for run in answers)
    advice = _advice(tasks, pairs, len(to_grade), bool(ruling_out), no_grade)
    verdict, reason, deciding_rules = _decide(tasks, pairs, rules, advice)
    if no_grade:
        if verdict == "WORSE":  # without a grade, only a critical rule can give it
            advice = (
                "But the new version breaks a critical rule in clearly more runs than the old one, "
                "so these runs give WORSE as soon as one answer has a grade."
            )
        verdict = "NOT ENOUGH EVIDENCE"
        reason = f"The scorer graded no answer, so nothing shows which version is better. {advice}"
    return Judgement(
        verdict=verdict,
        reason=reason,
        difference=sum(changes.values()) / len(known) if known else None,
        interval=_interval(pairs, "known") if known else None,
        changes=changes,
        counted=[
            run
            for pair, both in zip(pairs, runs, strict=True)
            for run in both
            if run.passed is None or not pair.service_failed
        ],
        pairs=len(pairs),
        missing=len(pairs) - len(known),
        causes=_causes(pairs),
        same_without_grade=sum(pair.same_without_grade for pair in pairs),
        rules=rules,
        deciding_rules=deciding_rules or ruling_out,
        to_grade=to_grade if verdict == "NOT ENOUGH EVIDENCE" else [],
    )


def compare(group: str, old: RunRecord, new: RunRecord) -> _Pair:
    service_failed = "service_failure" in (old.status, new.status)
    if old.passed is None and new.passed is None and equal(old.output, new.output):
        # Both runs would get the same grade, if the scorer judges nothing but the output.
        return _Pair(group, 0, 0, 0, service_failed, True)
    best = _passed(new, True) - _passed(old, False)
    worst = _passed(new, False) - _passed(old, True)
    known = None if service_failed or best != worst else best
    return _Pair(group, known, best, worst, service_failed, False)


def _passed(run: RunRecord, without_grade: bool) -> bool:
    return without_grade if run.passed is None else run.passed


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


def _interval(pairs: list[_Pair], reading: Reading) -> Interval:
    values = [(pair.group, getattr(pair, reading)) for pair in pairs]
    return cluster_bootstrap_ci(
        [(group, float(value)) for group, value in values if value is not None]
    )


def _decide(
    tasks: list[Task], pairs: list[_Pair], rules: list[BrokenRule], advice: str = ""
) -> tuple[Verdict, str, list[BrokenRule]]:
    """The verdict, its reason and the critical rules that decided it. The first rule that applies
    wins (ADR-0021). ``advice`` says what to do about the pairs without a result."""
    if too_few := too_few_tasks(tasks):
        return "NOT ENOUGH EVIDENCE", too_few, []
    known = [pair for pair in pairs if pair.known is not None]
    missing = len(pairs) - len(known)
    causes = _causes(pairs)
    # Whole numbers again: exactly 10% is still allowed.
    if 10 * missing > len(pairs):
        reason = f"More than 10% of the pairs of runs have no result, because of {causes}."
        return "NOT ENOUGH EVIDENCE", f"{reason} {advice}", []
    if clear := [rule for rule in rules if rule.interval[0] > 0]:
        reason = (
            "The new version breaks a critical rule in clearly more runs than the old one: the "
            "whole interval of the increase is above zero."
        )
        return "WORSE", reason, clear
    if (groups := len({pair.group for pair in known})) < MIN_GROUPS:
        reason = (
            f"Only {groups} different tasks have a result, because of {causes}, and a verdict "
            f"needs at least {MIN_GROUPS}."
        )
        return "NOT ENOUGH EVIDENCE", f"{reason} {advice}", []
    side = _side(_interval(pairs, "known"))
    more = [rule for rule in rules if rule.new > rule.old]
    if missing:
        without, best, worst = (
            "NOT ENOUGH EVIDENCE" if more and verdict == "BETTER" else verdict
            for verdict in (side, _side(_interval(pairs, "best")), _side(_interval(pairs, "worst")))
        )
        if not without == best == worst:
            return "NOT ENOUGH EVIDENCE", f"{_undecided(pairs, without, best, worst)} {advice}", []
    if side == "WORSE":
        return side, "The whole interval of the difference is below zero.", []
    if side == "BETTER":
        reason = "The whole interval of the difference is above zero."
        if more:
            return "NOT ENOUGH EVIDENCE", f"{reason} But {MORE_BROKEN}", more
        return side, reason, []
    reason = "The interval includes zero, so luck can explain the difference."
    return side, f"{reason} {_more_tasks(tasks)}", []


def _undecided(pairs: list[_Pair], without: Verdict, best: Verdict, worst: Verdict) -> str:
    """Why the missing pairs leave no verdict."""
    if not any(pair.ungraded for pair in pairs):
        return (
            "The pairs of runs with a service failure decide the verdict: without them it is "
            f"{without}, and with each one counted as a failed run it is {best}."
        )
    reason = (
        f"The pairs of runs without a result decide the verdict: without them it is {without}, "
        f"with each missing grade in favour of the new version it is {best}, and with each one "
        f"against it {worst}."
    )
    if any(pair.service_failed for pair in pairs):
        reason += " Here a service failure counts as a failed run."
    return reason


def _causes(pairs: list[_Pair]) -> str:
    """Why pairs have no result."""
    causes = {
        "service failures": any(pair.service_failed for pair in pairs),
        "missing grades": any(pair.ungraded for pair in pairs),
    }
    return " and ".join(name for name, found in causes.items() if found)


def _advice(
    tasks: list[Task], pairs: list[_Pair], to_grade: int, ruled_out: bool, no_grade: bool
) -> str:
    """What to do about the pairs without a result. ``ruled_out`` says that a critical rule stops
    BETTER whatever the grades are, and ``no_grade`` that no answer has one."""
    if to_grade:
        count = f"{to_grade} {'task' if to_grade == 1 else 'tasks'}"
        return f"Grade the answers of {count} and run the check again."
    if ruled_out:
        return f"Grades cannot change this verdict, because {MORE_BROKEN}"
    if not any(pair.service_failed for pair in pairs):
        return f"Grades cannot change this verdict. {_more_tasks(tasks)}"
    if no_grade or any(pair.ungraded for pair in pairs):
        return "Run the check again when the service works and more answers have a grade."
    return TRY_AGAIN


def _more_tasks(tasks: list[Task]) -> str:
    groups = count_groups(tasks)
    if groups < ENOUGH_GROUPS:
        return (
            f"What helps is more different tasks: you have {groups}, and 20 to 40 is a good number."
        )
    return (
        f"You already have {groups} different tasks, so more tasks or more runs can only show a "
        "small effect."
    )


def _side(interval: Interval) -> Verdict:
    low, high = interval
    return "WORSE" if high < 0 else "BETTER" if low > 0 else "NOT ENOUGH EVIDENCE"
