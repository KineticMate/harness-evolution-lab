"""Several tasks at a time change nothing but the time that a check takes."""

from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from check_project import same

from hel.cli import main


@pytest.mark.parametrize(("settings", "limit"), [("", 4), ("parallel: 2\n", 2)])
def test_tasks_run_at_the_same_time_and_never_share_a_folder(
    project, tmp_path, capsys, settings, limit
) -> None:
    """The first agents wait for each other. Then each one looks for files of the others in its
    own folder and counts the folders of all runs."""
    agent = f"""
import json, os, pathlib, sys, time
question = json.load(sys.stdin)["input"]
met = pathlib.Path(os.environ["AGENT_LOG"]).with_name("met")
pathlib.Path(question).touch()
(met / question).touch()
while len(list(met.iterdir())) < {limit}:
    time.sleep(0.01)
crowded = len(list(pathlib.Path.cwd().parents[1].iterdir())) > {limit}
print(json.dumps({{"output": [path.name for path in pathlib.Path().glob("q*")] + [crowded]}}))
"""
    (tmp_path / "met").mkdir()
    rows = [{"input": f"q{i}", "expected": [f"q{i}", False]} for i in range(8)]
    settings += "timeout_s: 30\n"
    project(old=same("1"), new=same("1"), tasks=rows, agent=agent, settings=settings)

    assert main(["check", "--yes", "--json"]) == 3

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (8, 8)
    assert f"at most {limit} tasks at a time" in output.err


@pytest.mark.parametrize("parallel", [1, 3, 8])
def test_the_order_is_the_same_for_every_number_of_tasks_at_a_time(project, parallel) -> None:
    made = project(
        old=same("11", tasks=6), new=same("11", tasks=6), settings=f"parallel: {parallel}\n"
    )

    main(["check", "--yes"])

    starts = [line.split() for line in made.starts()]
    if parallel == 1:
        assert [task for _, task in starts[::2]] == [task for _, task in starts[1::2]]
    # The first run of the first 4 tasks comes before everything else.
    assert {task for _, task in starts[:8]} == {"q0", "q1", "q2", "q3"}
    first = ""
    for name in same("", tasks=6):
        versions = [version for version, task in starts if task == name]
        # The two runs of a pair follow each other.
        assert [set(versions[:2]), set(versions[2:])] == [{"old", "new"}] * 2
        first += versions[0][0] + versions[2][0]
    # The old version goes first in half of the pairs, and not simply in every second one.
    assert first == "ononnononono"


def test_a_slow_task_does_not_hold_back_the_others_or_run_twice_at_a_time(project, capsys) -> None:
    """After its first two runs q0 waits until q1 has finished all its runs."""
    agent = """
import json, os, pathlib, sys, time
question = json.load(sys.stdin)["input"]
path = pathlib.Path(os.environ["AGENT_LOG"])

def log(event):
    with path.open("a") as file:
        file.write(f"{question} {event}\\n")

log("start")
if question == "q0" and path.read_text().count("q0 start") > 2:
    while path.read_text().count("q1 end") < 6:
        time.sleep(0.01)
log("end")
print(json.dumps({"output": "right"}))
"""
    options = {"agent": agent, "settings": "timeout_s: 30\n"}
    made = project(old=same("111", tasks=2), new=same("111", tasks=2), **options)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (6, 6)
    for task in ("q0", "q1"):
        events = [line.split()[1] for line in made.starts() if line.startswith(task)]
        assert events == ["start", "end"] * 6


def test_the_result_does_not_depend_on_which_run_finishes_first(project, capsys) -> None:
    """In the second check each of the first 4 tasks waits for both runs of the next one."""
    agent = """
import json, os, pathlib, sys, time
question = json.load(sys.stdin)["input"]
done = pathlib.Path(os.environ["AGENT_LOG"])
if done.exists() and question in "q0 q1 q2":
    while done.read_text().count(f"q{int(question[1]) + 1} ") < 2:
        time.sleep(0.01)
script = json.loads(pathlib.Path("script.json").read_text())
print(json.dumps({"output": "right" if script["steps"][question] == "1" else "wrong"}))
if done.exists():
    with done.open("a") as log:
        log.write(f"{question} ")
"""
    options = {"agent": agent, "settings": "timeout_s: 30\n"}
    old = same("0") | {"q0": "1", "q1": "1", "q5": "1"}
    made = project(old=old, new=same("1") | {"q0": "0"}, **options)
    results = []
    for _ in range(2):
        main(["check", "--yes", "--json"])
        results.append(json.loads(capsys.readouterr().out))
        made.log.touch()

    saved = Path(results[1]["results"]).read_text().splitlines()
    assert json.loads(saved[0])["task"] == results[1]["tasks"][3]["id"]
    for result in results:
        # The second check also leaves the results of the first one out of the copies.
        del result["results"], result["left_out"], result["seconds_interval"]
        del result["old"]["average_seconds"], result["new"]["average_seconds"]
    assert results[0] == results[1]


@pytest.mark.parametrize(
    ("module", "function", "number"),
    [
        (subprocess, "Popen", errno.EAGAIN),
        (shutil, "copy2", errno.EMFILE),
        (tempfile, "TemporaryFile", errno.EMFILE),
    ],
)
def test_a_limit_of_the_system_does_not_count_against_the_agent(
    project, monkeypatch, capsys, module, function, number
) -> None:
    """With many tasks at a time a check can reach the limit of processes or of open files."""
    original = getattr(module, function)
    runs = []

    def limited(*args, **options):
        # HEL also starts git, but only the agent gets a session of its own.
        if module is not subprocess or options.get("start_new_session"):
            runs.append(args)
            if len(runs) > 40:
                raise OSError(number, os.strerror(number))
        return original(*args, **options)

    project(old=same("111"), new=same("111"))
    monkeypatch.setattr(module, function, limited)
    # Without this a disk with copy-on-write would not need shutil.
    monkeypatch.setattr("hel.check.disk._clone", lambda source, target: False)

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert f"No verdict. The system reached a limit: {os.strerror(number)}. " in message
    assert "A lower `parallel` in hel.yaml can help." in message
    assert "Traceback" not in message
