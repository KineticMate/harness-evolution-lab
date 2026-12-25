"""Before the first run HEL shows what a check will do and waits for consent."""

from __future__ import annotations

import json
import sys

import pytest
from check_project import Terminal, same

from hel.cli import main


@pytest.mark.parametrize("answer", ["n\n", "\n", ""])
def test_the_plan_comes_first_and_without_a_yes_nothing_runs(
    project, monkeypatch, capsys, answer
) -> None:
    made = project(old=same("111"), new=same("111"), settings="timeout_s: 20\n")
    made.write("notes.txt", "untracked")
    made.write("odd\nCost: none", "a name that could pass for a line of the plan")
    monkeypatch.setattr(sys, "stdin", Terminal(answer))

    assert main(["check"]) == 2

    assert made.starts() == []
    output = capsys.readouterr()
    assert output.out == ""
    for part in (
        made.git("rev-parse", "--short", "HEAD").strip() + ' "work"',
        "Changed files (1): script.json",
        "Untracked files, which the old version does not have (2): notes.txt, 'odd\\nCost: none'",
        "8 tasks x 3 runs x 2 versions = 48",
        "at most 4 tasks at a time (`parallel` in hel.yaml), each run at most 20 s",
        "exit code 75, a service it needs was unavailable. HEL then repeats it once, together "
        "with the same run of the other version",
        "Cost: unknown. For an estimate now, set `cost_per_run_usd` in hel.yaml. If the agent "
        "prints `cost_usd` next to `output`, HEL can estimate the cost of the next check.\n",
        "Cost limit: none (`cost_limit_usd` in hel.yaml)\n",
        "tools are real",
        ".env are the same in both versions",
        "git history",
        "preview of hel check",
        "Nothing was run",
    ):
        assert part in output.err


def test_ctrl_c_instead_of_an_answer_says_that_nothing_was_run(
    project, monkeypatch, capsys
) -> None:
    class Interrupted(Terminal):
        def readline(self, *_: object) -> str:
            raise KeyboardInterrupt

    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    monkeypatch.setattr(sys, "stdin", Interrupted())

    assert main(["check"]) == 2

    assert made.starts() == []
    assert capsys.readouterr().err.endswith("No verdict. Nothing was run.\n")


def test_a_yes_in_the_terminal_starts_the_runs(project, monkeypatch, capsys) -> None:
    made = project(old=same("0"), new=same("1"))
    monkeypatch.setattr(sys, "stdin", Terminal("y\n"))

    assert main(["check"]) == 0

    assert len(made.starts()) == 16
    output = capsys.readouterr()
    assert output.out.splitlines()[0] == "BETTER"
    assert "[y/N]" in output.err


def test_yes_on_the_command_line_does_not_ask(project, capsys) -> None:
    project(old=same("0"), new=same("1"))

    assert main(["check", "--yes"]) == 0

    plan = capsys.readouterr().err
    assert "= 16" in plan
    assert "[y/N]" not in plan


def test_the_plan_is_part_of_the_json_when_nobody_can_consent(project, capsys) -> None:
    made = project(old=same("1", tasks=3), new=same("1", tasks=3))
    made.write("notes.txt", "untracked")

    assert main(["check", "--json", "--fail-on", "worse"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert made.starts() == []
    assert result["verdict"] is None
    assert result["reason"].endswith("To approve: hel check --yes --json --fail-on worse")
    assert (result["runs_planned"], result["runs_finished"]) == (6, 0)
    assert (result["changed_files"], result["untracked_files"]) == (["script.json"], ["notes.txt"])
    assert "tasks.jsonl" in result["left_out"]
    assert any("can only be NOT ENOUGH EVIDENCE" in warning for warning in result["warnings"])
    assert any("tools are real" in warning for warning in result["warnings"])
