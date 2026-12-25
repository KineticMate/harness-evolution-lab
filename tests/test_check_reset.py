"""The user's own command restores the state outside the project before every run."""

from __future__ import annotations

import json
import os
import sys

import pytest
from check_project import same

from hel.cli import main

SETTINGS = f"""\
reset: {sys.executable} -S reset.py
scorer: {sys.executable} -S judge.py
"""

# A counter outside the project stands for the database of an agent. The log shows what overlaps.
STATE = """
import json, os, pathlib, sys
place = pathlib.Path(os.environ["AGENT_LOG"]).parent
def log(event):
    with (place / "agent.log").open("a") as file:
        file.write(event + "\\n")
"""
RESET = """
log("reset starts")
(place / "counter").write_text("0")
log("reset ends")
"""
AGENT = """
import subprocess, time
if sys.argv[1:]:
    for _ in range(10000):
        log("child")
        time.sleep(0.001)
    sys.exit()
log("agent starts")
task = json.load(sys.stdin)
counter = place / "counter"
counter.write_text(str(int(counter.read_text()) + 1))
subprocess.Popen([sys.executable, "-S", "agent.py", "as a child"])
while not (place / "agent.log").read_text().endswith("child\\n"):
    time.sleep(0.001)
script = json.loads(pathlib.Path("script.json").read_text())
if script["steps"][task["input"]] == "s" and not (place / "failed").exists():
    (place / "failed").touch()
    sys.exit(75)
print('{"output": "done"}')
"""
JUDGE = """
log("judge starts")
json.load(sys.stdin)
print(json.dumps({"pass": (place / "counter").read_text() == "1"}))
log("judge ends")
"""


def test_nothing_overlaps_and_every_run_starts_from_the_same_state(project, capsys) -> None:
    """Only the new version has the scripts. One run repeats its pair after a service failure, and
    every agent leaves a child process that would go on writing."""
    made = project(old=same("1", 2), new={"q0": "1", "q1": "s"}, agent=STATE + AGENT, runs=1)
    made.write("hel.yaml", (made.root / "hel.yaml").read_text() + SETTINGS)
    made.write("reset.py", STATE + RESET)
    made.write("judge.py", STATE + JUDGE)

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr()
    assert "at most 1 task at a time" in output.err
    assert "erase each other's state" not in output.err
    for version in ("old", "new"):
        assert f"The {version} version: 2 of 2 runs correct" in output.out
    lines = made.starts()
    events = [line for n, line in enumerate(lines) if (line, lines[n - 1]) != ("child", "child")]
    one_run = [
        "reset starts", "reset ends", "agent starts", "child", "judge starts", "judge ends"
    ]  # fmt: skip
    assert events == one_run * 6


def test_the_plan_shows_both_scripts_and_warns_about_runs_at_the_same_time(project, capsys) -> None:
    settings = "reset: ./reset.sh --all\nscorer: python judge.py\nparallel: 3\n"
    made = project(old=same("1"), new=same("1"), settings=settings)
    made.write("judge.py", "")

    assert main(["check", "--json"]) == 2

    output = capsys.readouterr()
    plan, report = output.err, json.loads(output.out)
    assert made.starts() == []
    assert "Before every run of both versions: ./reset.sh --all (from the current files)" in plan
    assert "Both versions are judged by: python judge.py (from the current files)" in plan
    assert (report["reset"], report["scorer"]) == ("./reset.sh --all", "python judge.py")
    assert "at most 3 tasks at a time" in plan
    assert "each run, reset or scoring at most 300 s" in plan
    assert (
        "Warning: `parallel` is 3 and `reset` is set, so runs at the same time can erase each "
        "other's state. `parallel: 1` avoids this."
    ) in plan


@pytest.mark.parametrize(
    ("setting", "script"),
    [
        ("scorer", "python3 judge.py"),
        ("scorer", "env A=1 python3 ../a.py"),
        ("reset", "sh ../a.py"),
    ],
)
def test_a_script_that_the_copy_does_not_have_is_named_before_anything_runs(
    project, tmp_path, capsys, setting, script
) -> None:
    """One is a typing mistake. The other lies next to the project, and the copy has no such
    neighbour."""
    (tmp_path / "a.py").write_text("")
    made = project(old=same("1"), new=same("1"), settings=f"{setting}: {script}\n")

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert message == (
        f"\nNo verdict. `{setting}` names {script.split()[-1]}, and the copy of the project in "
        "which it runs does not have this file. Put it into the project or write its full path. "
        "Nothing was run.\n"
    )
    assert made.starts() == []


@pytest.mark.parametrize("script", ["python3 FOLDER/a.py", "bun run judge", "node ./judge"])
def test_a_command_that_can_name_another_file_is_not_refused(
    project, tmp_path, capsys, script
) -> None:
    """A full path outside the project, a task of a package and a name without its ending."""
    (tmp_path / "a.py").write_text("")
    settings = f"scorer: {script.replace('FOLDER', str(tmp_path))}\n"
    project(old=same("1"), new=same("1"), settings=settings)

    assert main(["check"]) == 2

    assert "To approve: hel check --yes" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("settings", "problem", "printed"),
    [
        (f"reset: {sys.executable} -S reset.py\n", "exit code 3", "\ncannot reach [DB_PASSWORD]"),
        ("reset: sleep 60\ntimeout_s: 0.2\n", "no end within 0.2 s", ""),
    ],
)
def test_a_failed_reset_ends_the_check_without_a_verdict(
    project, tmp_path, monkeypatch, capsys, settings, problem, printed
) -> None:
    """Without the reset the edit would be better. The secret has more lines than HEL shows."""
    monkeypatch.setenv("DB_PASSWORD", "\n".join(f"hunter{n}" for n in range(20)))
    made = project(old=same("0"), new=same("1"), settings=settings)
    reset = "import os, sys\nprint('cannot reach', os.environ['DB_PASSWORD'], file=sys.stderr)\n"
    made.write("reset.py", reset + "sys.exit(3)\n")

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] is None
    assert result["reason"].startswith("The reset command failed for task ")
    end = "This does not count against the agent. The next run would start from an unknown state, "
    end += f"so the check ends here.{printed}"
    # Nothing has run, so there is no file with runs.
    end += "\nStopped after 0 of 16 runs. Cost: USD 0.00."
    assert result["reason"].endswith(f": {problem}. {end}")
    assert made.starts() == []
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []
