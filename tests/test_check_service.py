"""Exit code 75 says that a service was unavailable. That is not a failure of the agent."""

from __future__ import annotations

import json

import pytest
from check_project import same

from hel.cli import main


def test_a_service_failure_repeats_the_pair_once_for_both_versions(project, capsys) -> None:
    """The old version solves two tasks at first and then loses them. Only the repeated pairs
    count. For q0 the version with the failure goes first."""
    old = same("0") | {"q0": "10", "q2": "10"}
    new = same("1") | {"q0": "s1", "q2": "s1"}
    made = project(old=old, new=new, runs=1)

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["improved"] == 8
    assert (result["old"]["service_failures"], result["new"]["service_failures"]) == (0, 2)
    assert (result["old"]["runs"], result["old"]["correct"]) == (8, 0)
    assert (result["new"]["runs"], result["new"]["correct"]) == (8, 8)
    for run in ("old q0", "new q0", "old q2", "new q2"):
        assert made.starts().count(run) == 2
    assert [line for line in made.starts() if "q0" in line][0] == "new q0"
    assert (result["runs_planned"], result["runs_repeated"], result["runs_finished"]) == (16, 4, 20)


def test_a_verdict_on_90_percent_of_the_pairs(project, capsys) -> None:
    """The interval comes from the 9 pairs with a result. The tenth cannot change the verdict."""
    old = same("0", tasks=10) | {"q6": "1", "q7": "1", "q8": "1", "q9": "11"}
    project(old=old, new=same("1", tasks=10) | {"q9": "ss"}, runs=1)

    assert main(["check", "--yes"]) == 0

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "BETTER"
    assert "+66.7 percentage points, 95% interval from +33.3 to +100.0" in output
    assert "Tasks: 6 improved, 0 worse, 3 unchanged, 1 without a result." in output
    assert (
        "Pairs of runs (old and new) without a result because of service failures: 1 of 10."
        in output
    )
    assert "The old version: 3 of 9 runs correct; crashes 0" in output
    assert "service failures 0" in output
    assert "The new version: 9 of 9 runs correct; crashes 0" in output
    assert "service failures 2" in output


@pytest.mark.parametrize(("failing", "without"), [("new", "BETTER"), ("old", "WORSE")])
def test_service_failures_on_exactly_10_percent_of_the_pairs(
    project, capsys, failing, without
) -> None:
    """Without the missing pair the interval is on one side of zero. An agent that reports a
    service failure when it cannot solve a task would win with that."""
    steps = {"old": same("1", tasks=10), "new": same("1", tasks=10)}
    other = "old" if failing == "new" else "new"
    steps[other] |= dict.fromkeys(("q0", "q1", "q2", "q3"), "0") | {"q9": "11"}
    steps[failing]["q9"] = "ss"
    project(**steps, runs=1)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    low, high = result["interval"]
    assert low > 0 if failing == "new" else high < 0
    assert (result["pairs"], result["pairs_missing"]) == (10, 1)
    assert f"without them it is {without}" in result["reason"]
    assert "with each one counted as a failed run it is NOT ENOUGH EVIDENCE" in result["reason"]


def test_more_than_10_percent_of_the_pairs_missing(project, capsys) -> None:
    """2 of 10 pairs are missing. All others improve, so both ways of counting agree."""
    old = same("0", tasks=10) | {"q8": "00", "q9": "00"}
    project(old=old, new=same("1", tasks=10) | {"q8": "ss", "q9": "ss"}, runs=1)

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "NOT ENOUGH EVIDENCE"
    assert "More than 10% of the pairs of runs have no result" in output
    assert "8 improved, 0 worse, 0 unchanged, 2 without a result." in output


def test_no_pair_has_a_result(project, capsys) -> None:
    """Both versions start, but in every pair one of them reports a service failure."""
    ways = {"old": same("11") | {"q0": "ss"}, "new": same("ss") | {"q0": "11"}}
    project(**ways, runs=1)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert "More than 10%" in result["reason"]
    assert (result["difference"], result["interval"]) == (None, None)
    assert (result["unchanged"], result["without_result"]) == (0, 8)
    assert {task["change"] for task in result["tasks"]} == {None}


def test_7_different_tasks_with_a_result_cannot_give_better(project, capsys) -> None:
    """One of 10 pairs is missing, and it is the only task of the eighth situation."""
    rows = [
        {"input": f"q{i}", "expected": "right", "group": "alone" if i == 9 else str(i % 7)}
        for i in range(10)
    ]
    old, new = same("0", tasks=10) | {"q9": "00"}, same("1", tasks=10) | {"q9": "ss"}
    project(old=old, new=new, tasks=rows, runs=1)

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    assert "Only 7 different tasks have a result, because of service failures" in output


def test_an_unavailable_service_is_not_called_a_version_that_does_not_start(
    project, capsys
) -> None:
    made = project(old=same("11"), new=same("ss"), runs=1)

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert "No verdict. A service that the new version needs is unavailable" in message
    assert "on the first 4 tasks" in message
    assert "the quota is used up" in message
    assert "gave no valid answer" not in message
    # Each of the 4 pairs got its repeat, and nothing else ran.
    assert len(made.starts()) == 16


@pytest.mark.parametrize(
    ("printed", "shown"),
    [
        ({"output": "right"}, ""),
        ({"error": "0 of 100 requests left"}, ": 0 of 100 requests left"),
        ({"error": {"status": 429}}, ': {"status": 429}'),
    ],
)
def test_exit_code_75_is_a_service_failure_whatever_the_agent_printed(
    project, capsys, printed, shown
) -> None:
    agent = f"import json, sys\nprint(json.dumps({printed}))\nsys.exit(75)\n"
    project(old=same("1"), new=same("1"), agent=agent)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert "A service that the old version needs is unavailable" in result["reason"]
    error = f"Its last error: exit code 75, a service failure{shown}\n"
    assert result["reason"].count(error.rstrip()) == 2
    assert [result[version]["service_failures"] for version in ("old", "new")] == [8, 8]


def test_a_service_that_comes_back_does_not_stop_the_check(project) -> None:
    made = project(old=same("01"), new=same("s1"), runs=1)

    assert main(["check", "--yes"]) == 3

    assert len(made.starts()) == 32


def test_a_version_that_also_crashes_does_not_start(project, capsys) -> None:
    """The service failures alone did not stop the first 4 tasks."""
    project(old=same("cc") | {"q3": "ss"}, new=same("11"), runs=1)

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert "The old version gave no valid answer" in message
    assert "the agent crashed" in message
    assert "A service that" not in message
    assert "quota" not in message
