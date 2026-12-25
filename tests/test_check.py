"""``hel check`` compares the last commit of a user's agent with the current files."""

from __future__ import annotations

import io
import json
import sys

import pytest
from check_project import same

from hel.cli import main


def test_an_edit_that_repairs_every_task_is_better(project, capsys) -> None:
    project(old=same("0"), new=same("1"))

    assert main(["check", "--yes"]) == 0

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "BETTER"
    assert "8 improved, 0 worse, 0 unchanged" in output
    assert "not permission to release" in output
    assert "preview of hel check" in output


def test_an_edit_that_breaks_every_task_is_worse(project, capsys) -> None:
    project(old=same("1"), new=same("0"))

    assert main(["check", "--yes"]) == 1

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "WORSE"
    assert "0 improved, 8 worse, 0 unchanged" in output
    assert "not permission to release" not in output


def test_a_changed_task_shows_how_many_runs_were_correct(project, capsys) -> None:
    """One run fewer is often luck, and the word "worse" alone hides that."""
    project(old=same("111"), new=same("111", 7) | {"q7": "110"}, runs=3)

    assert main(["check", "--yes"]) == 3

    assert '"q7" (3 correct, now 2)' in capsys.readouterr().out


def test_a_gain_on_one_task_is_not_enough_evidence(project, capsys) -> None:
    long = "q" * 70
    project(old=same("0", 7) | {long: "0"}, new=same("0", 7) | {long: "1"})

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "NOT ENOUGH EVIDENCE"
    assert "1 improved, 0 worse, 7 unchanged" in output
    assert "interval includes zero" in output
    assert "What helps is more different tasks, up to about 40. You have 8." in output
    assert f'"{"q" * 55}..."\n' in output


def test_seven_tasks_cannot_give_better(project, capsys) -> None:
    project(old=same("0", tasks=7), new=same("1", tasks=7))

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr()
    assert output.out.splitlines()[0] == "NOT ENOUGH EVIDENCE"
    missing = (
        "The task file has 7 tasks. A verdict needs at least 8 different tasks, so add 1 or more."
    )
    assert missing in output.out
    # The plan says it before anything runs.
    assert f"can only be NOT ENOUGH EVIDENCE. {missing}" in output.err


def test_40_tasks_do_not_get_the_advice_to_have_20_to_40(project, capsys) -> None:
    made = project(old=same("1", tasks=40), new=same("1", tasks=40))
    # Without Python in the agent, because it runs 80 times.
    settings = """agent: echo '{"output":1}'\ntasks: tasks.jsonl\nruns: 1\n"""
    made.write("hel.yaml", settings)
    made.commit()
    made.write("prompt.txt", "the edit")

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    assert "You already have 40 different tasks" in output
    assert "20 to 40" not in output
    # Only the warnings that the plan could not show yet.
    assert output.count("\nWarning: ") == 1
    assert "\nWarning: Both versions gave the same answer in 40 of 40 pairs of runs. " in output


@pytest.mark.parametrize(("old", "new", "code"), [("0", "0", 0), ("1", "0", 1)])
def test_fail_on_worse_accepts_a_check_without_enough_evidence(project, old, new, code) -> None:
    project(old=same(old), new=same(new))

    assert main(["check", "--yes", "--fail-on", "worse"]) == code


@pytest.mark.parametrize(
    "mark",
    [
        pytest.param(lambda i: {"input": f"q{i}", "group": "refund"}, id="same group"),
        pytest.param(lambda i: {"input": "q0", "metadata": {"user": i}}, id="same input"),
    ],
)
def test_wordings_of_one_situation_count_once(project, capsys, mark) -> None:
    rows = [{**mark(i), "expected": "right"} for i in range(9)]
    project(old=same("0" * 9, tasks=9), new=same("1" * 9, tasks=9), tasks=rows, runs=1)

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr()
    for text in (output.out, output.err):
        assert "has 9 tasks, but they count as 1, because tasks with the same input" in text


def test_averages_per_task_would_give_a_false_better(project, capsys) -> None:
    """Whole numbers put the lower limit at exactly zero. Averages of thirds put it at 1e-17, both
    the average of the differences and the difference of two rates."""
    old = ["110", "100", "000", "110", "000", "000", "000", "000"]
    new = ["111", "100", "111", "000", "100", "111", "111", "100"]
    rows = [{"input": f"q{i}", "expected": "right", "group": str(i)} for i in range(8)]
    project(
        old={f"q{i}": steps for i, steps in enumerate(old)},
        new={f"q{i}": steps for i, steps in enumerate(new)},
        tasks=rows,
    )

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "NOT ENOUGH EVIDENCE"
    assert "from 0.0 to +75.0" in output


def test_json_holds_the_verdict_and_the_result_of_each_task(project, capsys) -> None:
    old = dict(q0="000", q1="000", q2="000", q3="000", q4="111", q5="110", q6="111", q7="000")
    new = dict(q0="110", q1="110", q2="110", q3="110", q4="000", q5="100", q6="111", q7="000")
    made = project(old, new)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "NOT ENOUGH EVIDENCE"
    assert "interval includes zero" in result["reason"]
    assert result["interval"][0] < 0 < result["difference"] < result["interval"][1]
    assert (result["improved"], result["worse"], result["unchanged"]) == (4, 2, 2)
    assert result["old"]["commit"] == made.git("rev-parse", "HEAD").strip()
    assert (result["old"]["runs"], result["old"]["correct"]) == (24, 8)
    assert (result["new"]["runs"], result["new"]["correct"]) == (24, 12)
    task = result["tasks"][5]
    assert (task["input"], task["old_correct"], task["new_correct"]) == ("q5", 2, 1)
    assert task["change"] == "worse"
    assert result["cost_usd"] is None


@pytest.mark.parametrize("command", [["check", "--json"], ["check", "--json", "--yes"]])
def test_json_without_a_verdict_gives_the_reason(project, capsys, command) -> None:
    made = project(old=same("0"), new=same("1"))
    made.write("tasks.jsonl", "nonsense")

    assert main(command) == 2

    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] is None
    assert "tasks.jsonl, line 1" in result["reason"]


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_an_unexpected_error_inside_hel_is_no_verdict(
    project, tmp_path, monkeypatch, capsys, options
) -> None:
    """Python itself would end with 1, which means WORSE."""
    project(old=same("0"), new=same("1"))
    (tmp_path / "file").write_text("not a folder")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "file"))

    assert main(["check", "--yes", *options]) == 2

    output = capsys.readouterr()
    assert "Traceback" in output.err
    reason = json.loads(output.out)["reason"] if options else output.err
    assert "Unexpected error inside HEL: NotADirectoryError" in reason


def test_text_that_cannot_be_printed_does_not_change_the_exit_code(project, monkeypatch) -> None:
    """No terminal can show a lone surrogate, and this one cannot show Polish letters either."""
    agent = """
import json, pathlib
print(json.dumps({"output": pathlib.Path("script.json").read_text()[13:16]}))
"""
    rows = [{"input": f"\ud800 {i}", "expected": "new"} for i in range(7)]
    rows.append({"input": "zażółć", "expected": "new"})
    project(old=same("0"), new=same("0"), tasks=rows, agent=agent)
    written = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(written, encoding="latin-1"))

    assert main(["check", "--yes"]) == 0

    output = written.getvalue().decode("latin-1")
    assert output.startswith("BETTER\n")
    assert "\\ud800 6" in output
    assert "za\\u017có\\u0142\\u0107" in output
