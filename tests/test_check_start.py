"""A version that does not start ends the check early and never leads to a verdict."""

from __future__ import annotations

import json

import pytest
from check_project import same

from hel.cli import main


def test_an_old_version_that_reports_its_own_start_error_is_not_better(project, capsys) -> None:
    """The edit changes nothing that matters. The old version only misses a file, and says so."""
    made = project(old=same("ee"), new=same("11"))

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] is None
    assert "The old version gave no valid answer" in result["reason"]
    assert "the agent gave up" in result["reason"]
    assert result["runs_finished"] == len(made.starts()) == 8


@pytest.mark.parametrize(
    ("step", "error"),
    [
        ("c", "exit code 1\nthe agent crashed\n"),
        ("t", "no end within 1 s"),
        ("n", "no valid answer"),
        ("e", "the agent gave up"),
        ("x", "exit code 1: the agent gave up\nthe agent crashed\n"),
    ],
)
def test_a_new_version_without_a_valid_answer_ends_the_check(project, capsys, step, error) -> None:
    """Only the first run of the first 4 tasks is spent."""
    made = project(old=same("11"), new=same(step * 2), settings="timeout_s: 1\n")

    assert main(["check", "--yes"]) == 2

    output = capsys.readouterr()
    assert output.out == ""
    assert "No verdict. The new version gave no valid answer" in output.err
    assert "on the first 4 tasks" in output.err
    assert error in output.err
    assert "The old version gave" not in output.err
    assert sorted(made.starts()) == sorted(f"{v} q{i}" for v in ("old", "new") for i in range(4))


def test_an_answer_in_plain_text_is_shown_without_secrets(project, monkeypatch, capsys) -> None:
    """The most likely mistake of a first check. The error shows what the agent printed."""
    monkeypatch.setenv("SERVICE_API_KEY", "from-the-shell-1234")
    agent = 'import os\nprint("damaged 10061", os.environ["SERVICE_API_KEY"])\n'
    project(old=same("1"), new=same("1"), agent=agent)

    assert main(["check", "--yes"]) == 2

    error = capsys.readouterr().err
    assert 'no JSON object with "output"' in error
    assert "Instead, it printed:\ndamaged 10061 [SERVICE_API_KEY]" in error


def test_one_valid_answer_is_a_start_and_later_failures_count(project, capsys) -> None:
    """The old version crashes on every task but one, and its answer there is wrong."""
    project(old=same("c") | {"q3": "0"}, new=same("1"))

    assert main(["check", "--yes", "--json"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "BETTER"
    assert (result["old"]["crashes"], result["old"]["runs"]) == (7, 8)


def test_a_file_with_fewer_than_4_tasks_has_the_same_rule(project, capsys) -> None:
    """Both versions fail, and each one gets its own message."""
    made = project(old=same("ccc", tasks=2), new=same("eee", tasks=2))

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert "The old version gave no valid answer on the first 2 tasks" in message
    assert "The new version gave no valid answer on the first 2 tasks" in message
    assert len(made.starts()) == 4


def test_the_shown_error_lines_hold_no_secret(project, monkeypatch, capsys) -> None:
    agent = """
import os, sys
sys.exit("\\n".join([f"line {i}" for i in range(20)] + [os.environ["SERVICE_API_KEY"]]))
"""
    project(old=same("1"), new=same("1"), agent=agent)
    monkeypatch.setenv("SERVICE_API_KEY", "from-the-shell-1234")

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert "line 19\n[SERVICE_API_KEY]" in message
    assert "line 1\n" not in message
    assert "from-the-shell" not in message
