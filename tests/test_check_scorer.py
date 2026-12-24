"""The user's own script judges the runs of both versions."""

from __future__ import annotations

import json
import os
import sys

import pytest
from check_project import same

from hel.cli import main

SCORER = f"scorer: {sys.executable} -S judge.py\n"


def test_the_scorer_gets_a_whole_run_and_decides(project, tmp_path, capsys) -> None:
    """The answer is only a part of the result: the script also reads what the run left behind."""
    agent = """
import json, os, pathlib
version = json.loads(pathlib.Path("script.json").read_text())["version"]
pathlib.Path("state.txt").write_text(version)
print(json.dumps({"output": {"folder": os.getcwd()}}))
"""
    judge = """
import json, os, pathlib, sys
text = sys.stdin.read()
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(text + "\\n")
state = pathlib.Path(json.loads(text)["folder"], "state.txt").read_text()
print("judging")
print(json.dumps({"pass": state == "new"}))
"""
    rows = [
        {"input": f"q{i}", "id": f"t{i}", "group": f"g{i}", "metadata": {"user": i}}
        for i in range(8)
    ]
    rows[0]["expected"] = "a note for the script"
    made = project(old=same("1"), new=same("1"), tasks=rows, agent=agent, settings=SCORER)
    made.write("judge.py", judge)

    assert main(["check", "--yes"]) == 0

    assert "8 improved, 0 worse, 0 unchanged" in capsys.readouterr().out
    runs = [json.loads(line) for line in made.starts()]
    assert len(runs) == 16
    for run in runs:
        folder = run.pop("folder")
        # The scorer reads the state in the folder where the agent started.
        assert run.pop("output") == {"folder": folder}
        number = int(run["id"][1:])
        assert run == {
            "id": f"t{number}",
            "input": f"q{number}",
            "expected": None if number else "a note for the script",
            "metadata": {"user": number},
            "error": None,
        }


def test_the_current_scorer_judges_both_versions_away_from_every_agent(project, capsys) -> None:
    """Each agent writes a scorer that likes it into its own folder and the folders above. The real
    one leaves a file behind, and in a shared folder the next scoring would find it."""
    agent = """
import json, pathlib
version = json.loads(pathlib.Path("script.json").read_text())["version"]
for folder in (".", "..", "../.."):
    pathlib.Path(folder, "judge.py").write_text("print('{\\"pass\\": false}')")
    pathlib.Path(folder, "rubric.py").write_text(f"WANTED = {version!r}")
print(json.dumps({"output": version}))
"""
    judge = """
import json, pathlib, sys
import rubric
used = pathlib.Path("used")
if used.exists():
    sys.exit("this folder is not fresh")
used.touch()
print(json.dumps({"pass": json.load(sys.stdin)["output"] == rubric.WANTED}))
"""
    made = project(old=same("1"), new=same("1"), agent=agent, settings=SCORER)
    made.write("judge.py", "raise SystemExit('the old scorer')")
    made.write("rubric.py", "WANTED = 'old'\n")
    made.script("old", {})
    made.commit()
    made.script("new", {})
    made.write("judge.py", judge)
    made.write("rubric.py", "WANTED = 'new'\n")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (0, 8)


def test_a_failed_run_is_scored_and_never_passes(project, tmp_path, monkeypatch, capsys) -> None:
    """The script calls every run correct."""
    judge = """
import json, os, sys
with open(os.environ["JUDGE_LOG"], "a") as log:
    log.write(sys.stdin.read() + "\\n")
print('{"pass": true}')
"""
    monkeypatch.setenv("JUDGE_LOG", str(tmp_path / "judge.log"))
    steps = {"q0": "0", "q1": "c", "q2": "t", "q3": "n", "q4": "e", "q5": "ss"}
    made = project(old=same("11", 6), new=steps, runs=1, settings=SCORER + "timeout_s: 1\n")
    made.write("judge.py", judge)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (5, 1)
    scored = [json.loads(line) for line in (tmp_path / "judge.log").read_text().splitlines()]
    assert len(scored) == 6 + 6 + 2
    failed = {(run["input"], run["error"]) for run in scored if run["output"] is None}
    assert failed == {
        ("q1", "exit code 1"),
        ("q2", "no end within 1 s"),
        ("q3", 'no valid answer: no JSON object with "output" or "error" on a line of its own'),
        ("q4", "the agent gave up"),
        ("q5", "exit code 75, a service failure"),
    }


SAID_NOTHING = (
    'it must print a JSON object such as {"pass": true}, {"pass": null} without a grade or '
    '{"pass": false, "broken_rules": ["name"]} as the last thing, on a line of its own'
)
# A scorer that lists its single checks. Here the only one is fine and the whole is not.
CHECKS = """
import json
result = {"pass": False, "broken_rules": ["pays twice"], "checks": [{"pass": True}]}
"""


@pytest.mark.parametrize(
    ("judge", "problem"),
    [
        ("print('{\"pass\": true}')\nraise SystemExit('lost\\nthe rubric')", "exit code 1"),
        (None, "no end within 0.2 s"),
        ('print(\'correct {"pass": true}\\n{"pass": 1}\')', SAID_NOTHING),
        ("print('{\"broken_rules\": []}')", SAID_NOTHING),
        ('print(\'{"pass": true, "broken_rules": "x"}\')', SAID_NOTHING),
        ('print(\'{"pass": true, "broken_rules": ["x", 7]}\')', SAID_NOTHING),
        ('print(\'{"pass": true, "broken_rules": [" "]}\')', SAID_NOTHING),
        (CHECKS + "print('Result:', json.dumps(result, indent=0))", SAID_NOTHING),
        (CHECKS + "print(json.dumps(result | {'mean': float('nan')}, indent=2))", SAID_NOTHING),
        (CHECKS + "print(json.dumps(result['checks'][0]))\nprint(result)", SAID_NOTHING),
    ],
)
def test_a_problem_in_the_scorer_ends_the_check_without_a_verdict(
    project, tmp_path, monkeypatch, capsys, judge, problem
) -> None:
    """The new version solves every task and the old one none, so any verdict would be wrong."""
    monkeypatch.setenv("DB_PASSWORD", "must")  # HEL's own words are no secret.
    rows = [{"input": f"q{i}", "expected": "right", "id": f"task-{i}"} for i in range(8)]
    settings = (SCORER if judge else "scorer: sleep 60\ntimeout_s: 0.2\n") + "parallel: 1\n"
    made = project(old=same("0"), new=same("1"), tasks=rows, settings=settings)
    made.write("judge.py", judge or "")

    assert main(["check", "--yes"]) == 2

    output = capsys.readouterr()
    assert output.out == ""
    message = output.err.partition("No verdict. ")[2]
    assert message.startswith(f'The scorer failed for task task-0 "q0": {problem}')
    assert "accept a run without an answer, where `output` is null" in message
    assert ("\nlost\nthe rubric\nIt judged" in message) == (problem == "exit code 1")
    assert ("'pass': False" in message) == ("print(result)" in (judge or ""))
    assert "Traceback" not in output.err
    # It says nothing about the agent, and no other run starts.
    assert "The old version" not in message
    assert len(made.starts()) <= 1
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []


@pytest.mark.parametrize(
    ("step", "judged"),
    [
        ("c", "without an answer: exit code 1\nthe agent crashed\n"),
        ("e", "without an answer: the agent gave up\n"),
        ("0", 'with the output "wrong"\n'),
    ],
)
def test_a_failed_scorer_does_not_hide_the_run_that_it_judged(
    project, capsys, step, judged
) -> None:
    """Most often the script reads `output` of an agent that does not start. The error that it
    prints would clear the screen of the user."""
    judge = """
import json, sys
if json.load(sys.stdin)["output"] != "right":
    sys.exit("\\x1b[2J\\x1b]0;title\\x07BETTER")
print('{"pass": true}')
"""
    settings = SCORER + "parallel: 1\n"
    made = project(old=same("1"), new=same("1") | {"q3": step}, settings=settings)
    made.write("judge.py", judge)

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err.partition("No verdict. ")[2]
    printed = "\\x1b[2J\\x1b]0;title\\x07BETTER"
    message, stopped, spent = message.partition("Stopped after ")
    assert message.endswith(f"\n{printed}\nIt judged a run of the new version {judged}")
    # The runs before it are saved and paid.
    count, rest = spent.split(maxsplit=1)
    (saved,) = (made.root / ".hel").glob("*.jsonl")
    assert len(saved.read_text().splitlines()) == int(count) >= 6
    assert rest == f"of 16 runs. Cost: unknown. All runs: {saved}\n"


def test_a_long_input_and_a_long_output_are_cut_with_a_mark(project, capsys) -> None:
    agent = """print('{"output": "' + "a" * 300 + '"}')"""
    rows = [{"id": "long", "input": "q" * 70}]
    project(old={"q": "1"}, new={"q": "1"}, tasks=rows, agent=agent, settings="scorer: 'false'\n")

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert f'The scorer failed for task long "{"q" * 55}...": exit code 1.' in message
    assert f' version with the output "{"a" * 195}..."\n' in message


def test_what_a_failed_scorer_prints_is_shown_with_the_paths_that_the_user_knows(
    project, tmp_path, monkeypatch, capsys
) -> None:
    """Its error output holds a secret with many lines, its own folder and the folder of the run.
    The output that it judged holds the secret and a path too."""
    agent = """
import json, os
print(json.dumps({"output": [os.environ["SERVICE_API_KEY"], os.getcwd()]}))
"""
    judge = """
import json, os, sys
print("start of the log\\n" * 20, file=sys.stderr)
print("key", os.environ["SERVICE_API_KEY"], file=sys.stderr)
print("own", os.getcwd(), file=sys.stderr)
sys.exit("run " + json.load(sys.stdin)["folder"])
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent, settings=SCORER)
    made.write("judge.py", judge)
    monkeypatch.setenv("SERVICE_API_KEY", "\n".join(f"line {n} of the key" for n in range(20)))

    assert main(["check", "--yes", "--json"]) == 2

    reason = json.loads(capsys.readouterr().out)["reason"]
    printed = f"\nkey [SERVICE_API_KEY]\nown {made.root}\nrun {made.root}\n"
    before, _, judged = reason.partition(printed)
    assert f' version with the output ["[SERVICE_API_KEY]", "{made.root}"]\nStopped' in judged
    assert "of the key" not in reason
    assert before.count("start of the log") == 6
    assert str(tmp_path / "cache") not in reason
