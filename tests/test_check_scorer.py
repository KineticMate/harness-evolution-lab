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


@pytest.mark.parametrize("old_scorer", [None, "raise SystemExit('the old scorer')\n"])
def test_the_current_scorer_judges_both_versions_away_from_every_agent(
    project, capsys, old_scorer
) -> None:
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
    made = project(old=same("1"), new=same("1"), agent=agent)
    settings = (made.root / "hel.yaml").read_text()
    if old_scorer:
        made.write("judge.py", old_scorer)
        made.write("rubric.py", "WANTED = 'old'\n")
        made.write("hel.yaml", settings + SCORER)
        made.script("old", {})
        made.commit()
        made.script("new", {})
    made.write("hel.yaml", settings + SCORER)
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
    'it must print a JSON object such as {"pass": true} or {"pass": false, "broken_rules": '
    '["name"]} on a line of its own'
)


@pytest.mark.parametrize(
    ("judge", "problem"),
    [
        ("print('{\"pass\": true}')\nraise SystemExit('lost\\nthe rubric')", "exit code 1"),
        ("raise SystemExit(75)", "exit code 75"),
        ("print('{\"pass\": true}', flush=True)\nimport time\ntime.sleep(60)", "no end within 1 s"),
        ("print('correct {\"pass\": true}')", SAID_NOTHING),
        ('print(\'{"pass": true}\\n{"pass": 1}\')', SAID_NOTHING),
        ('print(\'{"pass": true, "broken_rules": "x"}\')', SAID_NOTHING),
        ('print(\'{"pass": true, "broken_rules": null}\')', SAID_NOTHING),
        ('print(\'{"pass": true, "broken_rules": ["x", 7]}\')', SAID_NOTHING),
        ('print(\'{"pass": true, "broken_rules": [" "]}\')', SAID_NOTHING),
        (None, "the command did not start: "),
    ],
)
def test_a_problem_in_the_scorer_ends_the_check_without_a_verdict(
    project, tmp_path, monkeypatch, capsys, judge, problem
) -> None:
    """The new version solves every task and the old one none, so any verdict would be wrong."""
    monkeypatch.setenv("DATABASE_SSL", "true")  # Its name is like that of a secret.
    rows = [{"input": f"q{i}", "expected": "right", "id": f"task-{i}"} for i in range(8)]
    options = {"tasks": rows, "settings": SCORER + "timeout_s: 1\nparallel: 1\n"}
    made = project(old=same("0"), new=same("1"), **options)
    if judge is None:
        settings = (made.root / "hel.yaml").read_text()
        made.write("hel.yaml", settings.replace(SCORER, "scorer: ./no-such-judge\n"))
    else:
        made.write("judge.py", judge)

    assert main(["check", "--yes"]) == 2

    output = capsys.readouterr()
    assert output.out == ""
    message = output.err.partition("No verdict. ")[2]
    assert message.startswith(f'The scorer failed on task task-0 "q0": {problem}')
    assert "accept a run without an answer, where `output` is null" in message
    assert ("lost\nthe rubric" in message) == ("rubric" in (judge or ""))
    assert "Traceback" not in output.err
    # It says nothing about the agent, and no other run starts.
    assert "The old version" not in message
    assert len(made.starts()) == 1
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []


def test_what_a_failed_scorer_prints_is_shown_with_the_paths_that_the_user_knows(
    project, tmp_path, monkeypatch, capsys
) -> None:
    """Its error output holds a secret, its own folder and the folder of the run."""
    judge = """
import json, os, sys
print("start of the log\\n" * 20, file=sys.stderr)
print("key", os.environ["SERVICE_API_KEY"], file=sys.stderr)
print("own", os.getcwd(), file=sys.stderr)
sys.exit("run " + json.load(sys.stdin)["folder"])
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), settings=SCORER)
    made.write("judge.py", judge)
    monkeypatch.setenv("SERVICE_API_KEY", "from-the-shell-1234")

    assert main(["check", "--yes", "--json"]) == 2

    reason = json.loads(capsys.readouterr().out)["reason"]
    assert reason.endswith(f"\nkey [SERVICE_API_KEY]\nown {made.root}\nrun {made.root}")
    assert reason.count("start of the log") < 10
    assert str(tmp_path / "cache") not in reason
