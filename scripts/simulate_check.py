"""How often the verdict rules of ``hel check`` are right (ADR-0021).

Synthetic agents pass or fail each task with a known chance, and ``hel.check.judge`` gives the
verdict, as in a real check. No model is called. The seeds are fixed, so everybody gets the same
numbers. It takes one to two minutes on 10 processor cores:

    python scripts/simulate_check.py
"""

from __future__ import annotations

import argparse
import random
from collections.abc import Callable
from functools import lru_cache
from multiprocessing import Pool

from hel.check import judge as rules
from hel.check.runner import RunRecord
from hel.check.settings import Task
from hel.evaluation.statistics import cluster_bootstrap_ci

RUNS = 3  # per task and version, the default of hel check
GAIN = 0.2
CHECKS = 10
ATTEMPTS = 5
RULE = "the rule"


@lru_cache(maxsize=8)
def interval(differences: tuple[tuple[str, float], ...]) -> tuple[float, float]:
    return cluster_bootstrap_ci(list(differences))


# The judge asks twice for the same interval, which takes nearly all the time of a trial.
rules.cluster_bootstrap_ci = lambda differences: interval(tuple(differences))


def difficulties(tasks: int, rng: random.Random) -> list[float]:
    """The chance of the old version on each task. Most tasks are mostly easy or mostly hard."""
    return [rng.betavariate(0.5, 0.5) for _ in range(tasks)]


def improved(chances: list[float], gain: float) -> list[float]:
    """The same tasks for a version that solves more of them, by ``gain`` on average. Each task gets
    the same share of what it lacks to 100%, so hard tasks gain most and easy ones nearly nothing.
    """
    room = 1 - sum(chances) / len(chances)
    share = min(1.0, gain / room)
    return [chance + (1 - chance) * share for chance in chances]


def repaired(chances: list[float], gain: float, rng: random.Random) -> list[float]:
    """The same gain on average from some of the tasks, which always pass after the edit."""
    share = gain / (1 - sum(chances) / len(chances))
    return [1.0 if rng.random() < share else chance for chance in chances]


def run(
    version: str,
    chances: list[float],
    rng: random.Random,
    *,
    first: int = 0,
    runs: int = RUNS,
    breaks: float = 0.0,
) -> list[RunRecord]:
    return [
        RunRecord(
            task=str(number),
            repeat=repeat,
            attempt=0,
            version=version,
            status="answered",
            passed=rng.random() < chance,
            broken_rules=[RULE] if rng.random() < breaks else [],
            output=None,
            error=None,
            stderr="",
            cost_usd=None,
            seconds=0,
        )
        for number, chance in enumerate(chances)
        for repeat in range(first, first + runs)
    ]


def verdict_on(records: list[RunRecord]) -> rules.Judgement:
    names = sorted({record.task for record in records})
    return rules.judge([Task(name, name, name, {}, None, None) for name in names], records)


def one_check(tasks: int, gain: float, runs: int, some_tasks: bool, seed: int) -> list[bool]:
    rng = random.Random(seed)
    old = difficulties(tasks, rng)
    new = repaired(old, gain, rng) if some_tasks else improved(old, gain)
    result = verdict_on(run("old", old, rng, runs=runs) + run("new", new, rng, runs=runs))
    return [result.verdict == "BETTER", result.verdict == "WORSE"]


def many_checks(tasks: int, seed: int) -> list[bool]:
    """Edits that change nothing: ten checks, five attempts that start over, and five that add."""
    rng = random.Random(seed)
    chances = difficulties(tasks, rng)
    checks = [
        run("old", chances, rng, first=RUNS * number)
        + run("new", chances, rng, first=RUNS * number)
        for number in range(CHECKS)
    ]
    alone = [verdict_on(records).verdict == "BETTER" for records in checks]
    added = [
        verdict_on(sum(checks[: number + 1], [])).verdict == "BETTER" for number in range(ATTEMPTS)
    ]
    return [any(alone), any(alone[:ATTEMPTS]), any(added)]


def critical_rule(tasks: int, old_breaks: float, new_breaks: float, seed: int) -> list[bool]:
    """BETTER without critical rules, with a softer rule, and with the accepted one."""
    rng = random.Random(seed)
    old = difficulties(tasks, rng)
    records = run("old", old, rng, breaks=old_breaks)
    records += run("new", improved(old, GAIN), rng, breaks=new_breaks)
    result = verdict_on(records)
    helped = result.interval is not None and result.interval[0] > 0
    # The softer rule blocks only what the old version never did, or a clear increase.
    softer = helped and all(rule.old > 0 and rule.interval[0] <= 0 for rule in result.rules)
    return [helped, softer, result.verdict == "BETTER"]


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--trials", type=int, default=500)
    trials = parser.parse_args().trials
    with Pool() as pool:

        def shares(simulate: Callable[..., list[bool]], *settings: float) -> list[str]:
            """How often each answer of the simulation was yes."""
            seeds = [(*settings, seed) for seed in range(trials)]
            found = pool.starmap(simulate, seeds, chunksize=10)
            return [f"{100 * sum(column) / trials:.1f}%" for column in zip(*found, strict=True)]

        print(f"{trials} trials for each line, {RUNS} runs per task and version")
        print("Where a line names no edit, it helps all tasks, the hard ones most.\n")
        for gain in (0.0, GAIN / 2, GAIN):
            for tasks in (8, 20, 40):
                better, worse = shares(one_check, tasks, gain, RUNS, False)
                points = f"{100 * gain:.0f} points"
                print(f"True gain {points}, {tasks} tasks: BETTER {better}, WORSE {worse}")
        print("\nTwo kinds of edits, and more runs or more tasks:")
        for some_tasks, edit in (
            (False, "helps all tasks, the hard ones most"),
            (True, "repairs some tasks and does nothing for the others"),
        ):
            small, few, runs, tasks = (
                shares(one_check, *size, some_tasks)[0]
                for size in (
                    (20, GAIN / 2, RUNS),
                    (20, GAIN, RUNS),
                    (20, GAIN, 2 * RUNS),
                    (40, GAIN, RUNS),
                )
            )
            print(
                f"  an edit that {edit}:\n"
                f"    true gain {100 * GAIN / 2:.0f} points: BETTER {small} with 20 tasks\n"
                f"    true gain {100 * GAIN:.0f} points: BETTER {few} with 20 tasks, {runs} with "
                f"twice the runs, {tasks} with twice the tasks"
            )
        ten, over, added = shares(many_checks, 20)
        print("\nEdits that change nothing, on the same 20 tasks:")
        print(f"  at least one BETTER in {CHECKS} checks: {ten}")
        print(f"  a BETTER in up to {ATTEMPTS} attempts that start over: {over}")
        print(f"  a BETTER in up to {ATTEMPTS} attempts that add runs: {added}")
        print(f"\nTrue gain {100 * GAIN:.0f} points, 20 tasks, one critical rule:")
        for before, after in ((1, 1), (1, 5)):
            none, softer, accepted = shares(critical_rule, 20, before / 60, after / 60)
            print(
                f"  broken in {before} of 60 runs before and {after} of 60 after: BETTER {none} "
                f"without the rule, {softer} with a softer one, {accepted} with the accepted one"
            )


if __name__ == "__main__":
    main()
