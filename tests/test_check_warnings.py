"""Warnings show the price of an edit and never change the verdict."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from check_project import PRINTING_AGENT, same

from hel.cli import main


def test_the_response_time_is_that_of_the_agent_only(project, capsys) -> None:
    """The reset and the scorer take longer than the agent, and each run comes between the two. An
    answer without a grade counts."""
    agent = """
import time
time.sleep(0.05)
print('{"output": 1, "cost_usd": 0.1}')
"""
    script = """
import os, time
start = time.time()
time.sleep(0.3)
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{start} {time.time()}\\n")
print('{"pass": null}')
"""
    settings = "".join(f"{name}: {sys.executable} -S slow.py\n" for name in ("scorer", "reset"))
    made = project(old=same("1", 1), new=same("1", 1), agent=agent, settings=settings)
    made.write("slow.py", script)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    runs = [json.loads(line) for line in Path(result["results"]).read_text().splitlines()]
    times = [tuple(map(float, line.split())) for line in made.starts()]
    for run, (_, reset_end), (scorer_start, _) in zip(runs, times[::2], times[1::2], strict=True):
        assert 0.05 <= run["seconds"] <= scorer_start - reset_end + 0.001
        assert result[run["version"]]["average_seconds"] == run["seconds"]
        assert result[run["version"]]["average_cost_usd"] == 0.1
    assert result["cost_usd"] == 0.2


def warnings(result: dict) -> list[str]:
    return result["warnings"][1:]  # The first one is about real tools.


@pytest.mark.parametrize(
    ("cost", "slower", "warned"), [(0.11, 0.16, True), (0.1099, 0.14, False)], ids=["10%", "less"]
)
def test_a_better_edit_that_is_more_expensive_and_slower_stays_better(
    project, seconds, capsys, cost, slower, warned
) -> None:
    """The old version fails for q8. Neither run of that pair counts for the averages. HEL cannot
    measure a difference of 0.04 s, however large its share is."""
    seconds["new"] = slower
    old = {f"q{i}": [{"output": "wrong", "cost_usd": 0.1}] for i in range(8)}
    new = {task: [{"output": "right", "cost_usd": cost}] for task in old}
    old["q8"], new["q8"] = [{"error": "x", "cost_usd": 9}], [{"output": "x", "cost_usd": 9}]
    project(old=old, new=new, agent=PRINTING_AGENT, runs=1)

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["average_cost_usd"], result["new"]["average_cost_usd"]) == (0.1, cost)
    assert (result["pairs_with_two_answers"], result["pairs_with_two_costs"]) == (8, 8)
    assert result["cost_interval_usd"] == pytest.approx([cost - 0.1] * 2)
    assert result["seconds_interval"] == pytest.approx([slower - 0.1] * 2)
    assert result["tasks_with_same_repeats"] is None  # There is one run for each task.
    if not warned:
        assert warnings(result) == []
        return
    expensive, slow = warnings(result)
    assert expensive.startswith(
        "The new version costs more: USD 0.11 for each run on average, before USD 0.10 (8 of 9 "
        "pairs of runs, those with two answers and two costs). "
    )
    assert slow.startswith(
        "The new version is slower: 0.16 s for each run on average, before 0.10 s (8 pairs of runs "
        "with two answers). "
    )


def test_variants_of_one_situation_count_once_in_every_warning(project, seconds, capsys) -> None:
    """Six variants are more expensive and wrong. As single tasks they would give two warnings, but
    the two other tasks are cheaper and as good as before."""
    rows = [{"input": f"q{i}", "expected": "right", "category": "refund"} for i in range(8)]
    for row in rows[:6]:
        row["group"] = "one situation"
    old = {f"q{i}": [{"output": "right", "cost_usd": 0.1}] for i in range(8)}
    new = {f"q{i}": [{"output": "wrong", "cost_usd": 0.13}] for i in range(6)}
    new |= {f"q{i}": [{"output": "right", "cost_usd": 0.09}] for i in (6, 7)}
    project(old=old, new=new, tasks=rows, agent=PRINTING_AGENT)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert result["cost_interval_usd"] == pytest.approx([-0.01, 0.03])
    assert result["categories"][0]["interval"] == [-1, 0]
    # The one before it says that 3 different tasks are too few for a verdict.
    assert warnings(result)[1:] == []


def test_a_drop_in_one_category_does_not_stop_a_better_edit(project, seconds, capsys) -> None:
    """One category gets worse, one gets better and one loses a single task, which can be luck. Two
    tasks are too few to tell."""
    changes = {"refund\n": "---", "order": "++++++", "mixed": "-=====", "few": "--"}
    changes[None] = "+++++++++"
    rows, old, new = [], {}, {}
    for category, steps in changes.items():
        for step in steps:
            name = f"q{len(rows)}"
            rows.append({"input": name, "expected": "right"})
            if category:
                rows[-1]["category"] = category
            old[name], new[name] = {"-": "10", "=": "11", "+": "01"}[step]
    project(old=old, new=new, tasks=rows)

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert warnings(result) == [
        "The new version has fewer correct answers in the category 'refund\\n': 0 of 3 runs, "
        "before 3 of 3. The verdict is about all tasks together, so look at the tasks of this "
        "category before you keep the edit."
    ]
    assert [list(category.values()) for category in result["categories"]] == [
        ["refund\n", 3, 3, 0, [-1, -1]],
        ["order", 6, 0, 6, [1, 1]],
        ["mixed", 6, 6, 5, [-0.5, 0]],
        ["few", 2, 2, 0, None],
    ]


def test_the_same_answers_in_both_versions(project, seconds, capsys) -> None:
    """Two spellings of one JSON value are the same, also in the repeats of one version. The new
    version gives one other answer. One expensive run does not make it clearly more expensive."""
    value = {"output": {"price": 5, "text": "a"}, "cost_usd": 0.1}
    same_value = {"output": {"text": " a", "price": 5.0}, "cost_usd": 0.1}
    old = {f"q{i}": [value, same_value] for i in range(5)}
    new = {task: [same_value, same_value] for task in old}
    new["q0"] = [same_value | {"cost_usd": 1}, same_value]
    new["q4"] = [same_value, {"output": "other"}]
    project(old=old, new=new, agent=PRINTING_AGENT)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["pairs_with_same_answer"], result["pairs"]) == (9, 10)
    assert result["tasks_with_same_repeats"] == 4
    # The one before it says that 5 tasks are too few for a verdict.
    assert warnings(result)[1:] == [
        "Both versions gave the same answer in 9 of 10 pairs of runs. Perhaps the edit never took "
        "effect, or it touches only a few tasks. Check that the agent uses what you changed."
    ]


def test_every_repeat_of_every_task_gives_the_same_answer(project, seconds, capsys) -> None:
    old = {f"q{i}": [{"output": "a"}] * 2 for i in range(4)}
    project(old=old, new={task: [{"output": "b"}] * 2 for task in old}, agent=PRINTING_AGENT)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert result["tasks_with_same_repeats"] == 4
    assert warnings(result)[1:] == [
        "Every repeat of every task gave the same answer, in both versions. More runs would cost "
        "money and show nothing new, but more different tasks help. A cache of the agent or of its "
        "provider can be the reason."
    ]


def test_the_same_answer_with_another_grade_is_a_difference(project, seconds, capsys) -> None:
    """The agent always says the same, and the scorer reads the file that it wrote. The second runs
    of both versions are wrong, and one of them also breaks a rule."""
    agent = """
import json, os, pathlib, sys
question = json.load(sys.stdin)["input"]
version = json.loads(pathlib.Path("script.json").read_text())["version"]
log = pathlib.Path(os.environ["AGENT_LOG"])
with log.open("a") as file:
    file.write(f"{version} {question}\\n")
first = log.read_text().splitlines().count(f"{version} {question}") == 1
order = "right" if version == "new" and first else "wrong"
twice = " twice" if (version, question, first) == ("old", "q0", False) else ""
pathlib.Path("order.txt").write_text(order + twice)
print('{"output": "done"}')
"""
    judge = """
import json, pathlib, sys
order = pathlib.Path(json.load(sys.stdin)["folder"], "order.txt").read_text()
rules = ["pays twice"] if order.endswith("twice") else []
print(json.dumps({"pass": order == "right", "broken_rules": rules}))
"""
    settings = f"scorer: {sys.executable} -S judge.py\n"
    made = project(old=same("11"), new=same("11"), agent=agent, settings=settings)
    made.write("judge.py", judge)

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 8)
    assert (result["pairs_with_same_answer"], result["tasks_with_same_repeats"]) == (7, 0)
    assert warnings(result) == []


def test_two_crashes_are_not_the_same_answer(project, seconds, capsys) -> None:
    """All other answers are the same in both versions, and q2 changes its answer."""
    steps = {f"q{i}": [{"output": "a"}] * 2 for i in range(4)}
    steps |= {"q2": [{"output": "a"}, {"output": "b"}], "q3": [{"exit": 1}] * 2}
    project(old=steps, new=steps, agent=PRINTING_AGENT)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["pairs_with_same_answer"], result["pairs"]) == (6, 8)
    assert result["tasks_with_same_repeats"] == 2
    assert warnings(result)[1:] == []


@pytest.mark.parametrize("parallel", [1, 4])
def test_runs_that_the_time_limit_ended(project, seconds, capsys, parallel) -> None:
    """The timeout next to a service failure does not count for the verdict, so not here either. A
    crash is no timeout."""
    old = same("1") | {"q0": "t", "q1": "c", "q9": "ss"}
    new = same("1") | {"q0": "t", "q2": "t", "q9": "tt"}
    settings = f"timeout_s: 1.5\nparallel: {parallel}\n"
    project(old=old, new=new, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["timeouts"], result["new"]["timeouts"]) == (1, 2)
    advice = " If tasks at the same time slow each other down, lower `parallel`, now 4."
    assert warnings(result) == [
        "The time limit of 1.5 s ended 3 of 16 runs (1 of the old version, 2 of the new one). They "
        "count as failed. If the agent needs more time, raise `timeout_s` in hel.yaml."
        + (advice if parallel > 1 else "")
    ]


def test_no_pair_counts_because_of_service_failures(project, seconds, capsys) -> None:
    """Each version answers once, so the check goes on, but every pair has a service failure."""
    project(old={"q0": "11", "q1": "ss"}, new={"q0": "ss", "q1": "11"}, runs=1)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert result["difference"] is None
    assert not any("time limit" in warning for warning in result["warnings"])
