"""Warnings show the price of an edit and never change the verdict."""

from __future__ import annotations

import json

import pytest
from check_project import PRINTING_AGENT, same

from hel.cli import main


def test_the_response_time_is_that_of_the_agent_only(project, capsys) -> None:
    """The reset and the scorer take longer than the agent. An answer without a grade counts."""
    agent = """
import time
time.sleep(0.05)
print('{"output": 1, "cost_usd": 0.1}')
"""
    settings = "scorer: sh slow.sh\nreset: sh slow.sh\n"
    made = project(old=same("1", 1), new=same("1", 1), agent=agent, settings=settings)
    made.write("slow.sh", """sleep 0.3; echo '{"pass": null}'""")

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    for version in ("old", "new"):
        assert 0.05 <= result[version]["average_seconds"] < 0.3
        assert result[version]["average_cost_usd"] == 0.1
    assert result["cost_usd"] == 0.2


def warnings(result: dict) -> list[str]:
    return result["warnings"][1:]  # The first one is about real tools.


@pytest.mark.parametrize(
    ("cost", "sleep", "warned"), [(0.11, 0.15, True), (0.1099, 0.0, False)], ids=["10%", "less"]
)
def test_a_better_edit_that_is_more_expensive_and_slower_stays_better(
    project, capsys, cost, sleep, warned
) -> None:
    """The old version fails for q8. Neither run of that pair counts for the averages."""
    old = {f"q{i}": [{"output": "wrong", "cost_usd": 0.1}] for i in range(8)}
    new = {task: [{"output": "right", "cost_usd": cost, "sleep": sleep}] for task in old}
    old["q8"], new["q8"] = [{"error": "x", "cost_usd": 9}], [{"output": "x", "cost_usd": 9}]
    project(old=old, new=new, agent=PRINTING_AGENT, runs=1)

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["average_cost_usd"], result["new"]["average_cost_usd"]) == (0.1, cost)
    assert (result["pairs_with_two_answers"], result["pairs_with_two_costs"]) == (8, 8)
    assert result["cost_interval_usd"][0] == pytest.approx(cost - 0.1)
    if not warned:
        assert warnings(result) == []
        return
    expensive, slow = warnings(result)
    assert expensive.startswith(
        "The new version costs more: USD 0.11 for each run on average, before USD 0.10 (8 pairs of "
        "runs with two answers)."
    )
    assert slow.startswith("The new version is slower: 0.")


def test_a_drop_in_one_category_does_not_stop_a_better_edit(project, capsys) -> None:
    """Three categories: one gets worse, one gets better and one changes both ways."""
    changes = {"refund\n": "--", "order": "++++++", "mixed": "-+", None: "++++"}
    rows, old, new = [], {}, {}
    for category, steps in changes.items():
        for step in steps:
            name = f"q{len(rows)}"
            rows.append({"input": name, "expected": "right"})
            if category:
                rows[-1]["category"] = category
            old[name], new[name] = ("1", "0") if step == "-" else ("0", "1")
    project(old=old, new=new, tasks=rows)

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert warnings(result) == [
        "The new version has fewer correct answers in the category 'refund\\n': 0 of 2 runs, "
        "before 2 of 2. The verdict is about all tasks together, so look at the tasks of this "
        "category before you keep the edit."
    ]
    assert [list(category.values()) for category in result["categories"]] == [
        ["refund\n", 2, 2, 0, [-1, -1]],
        ["order", 6, 0, 6, [1, 1]],
        ["mixed", 2, 1, 1, [-1, 1]],
    ]


@pytest.mark.parametrize(("last", "same_answers"), [("other", 9), ("crash", 8)])
def test_the_same_answers_in_both_versions(project, capsys, last, same_answers) -> None:
    """Two spellings of one JSON value are the same. Two crashes are not the same answer. One
    expensive run does not make the new version clearly more expensive."""
    old = {f"q{i}": [{"output": {"price": 5, "text": "a"}, "cost_usd": 0.1}] for i in range(10)}
    new = {task: [{"output": {"text": " a", "price": 5.0}, "cost_usd": 0.1}] for task in old}
    new["q0"][0]["cost_usd"] = 1
    if last == "other":
        new["q9"] = [{"output": "other"}]
    else:
        old["q8"] = new["q8"] = old["q9"] = new["q9"] = [{"exit": 1}]
    project(old=old, new=new, agent=PRINTING_AGENT, runs=1)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["pairs_with_same_answer"], result["pairs"]) == (same_answers, 10)
    assert result["tasks_with_same_repeats"] is None  # There is one run for each task.
    said = [
        "Both versions gave the same answer in 9 of 10 pairs of runs. Perhaps the edit never took "
        "effect, or it touches only a few tasks. Check that the agent uses what you changed."
    ]
    assert warnings(result) == (said if last == "other" else [])


@pytest.mark.parametrize("steady", [4, 2])
def test_every_repeat_of_every_task_gives_the_same_answer(project, capsys, steady) -> None:
    """In the second check one version changes its answer once, and one task has no answer."""
    old = {f"q{i}": [{"output": "a"}] * 2 for i in range(4)}
    new = {task: [{"output": "b"}] * 2 for task in old}
    if steady == 2:
        new["q2"] = [{"output": "b"}, {"output": "c"}]
        old["q3"] = new["q3"] = [{"exit": 1}] * 2
    project(old=old, new=new, agent=PRINTING_AGENT)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert result["tasks_with_same_repeats"] == steady
    said = [
        "Every repeat of every task gave the same answer, in both versions. More runs would cost "
        "money and show nothing new, but more different tasks help. A cache of the agent or of its "
        "provider can be the reason."
    ]
    # The one before it says that 4 tasks are too few for a verdict.
    assert warnings(result)[1:] == (said if steady == 4 else [])
