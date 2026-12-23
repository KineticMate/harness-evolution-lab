"""``hel check`` as a real process: signals, child processes and clean output."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from check_project import Project, same

HEL = [sys.executable, "-m", "hel.cli", "check"]

# Starts a child that keeps standard output open, and writes down its process id.
CHILD = """
import json, os, subprocess, sys, time
print("noise")
print("noise", file=sys.stderr)
question = json.load(sys.stdin)["input"]
child = subprocess.Popen(["sleep", "60"])
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{child.pid}\\n")
print(json.dumps({"output": "right"}), flush=True)
"""


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "gave up after 10 s"
        time.sleep(0.02)


def is_gone(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    return False


def copies(tmp_path: Path) -> list[str]:
    return os.listdir(tmp_path / "cache" / "hel" / "check")


def start(made: Project, *options: str) -> subprocess.Popen[str]:
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    return subprocess.Popen(
        [*HEL, *options],
        cwd=made.root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@pytest.mark.parametrize("sent", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_stopped_check_leaves_no_process_and_no_copy(project, tmp_path, sent) -> None:
    """The third run hangs with a child process when the user stops the check."""
    agent = CHILD + "if len(open(os.environ['AGENT_LOG']).readlines()) == 3: time.sleep(60)\n"
    made = project(old=same("1", tasks=2), new=same("1", tasks=2), agent=agent)
    hel = start(made, "--yes", "--json")
    wait_until(lambda: len(made.starts()) == 3)
    assert len(copies(tmp_path)) == 1

    hel.send_signal(sent)
    output, _ = hel.communicate(timeout=10)

    assert hel.returncode == 2
    result = json.loads(output)
    assert result["verdict"] is None
    assert "2 of 4 runs" in result["reason"]
    assert "tasks" not in result
    assert copies(tmp_path) == []
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))
    (saved,) = (made.root / ".hel").glob("*.jsonl")
    assert len(saved.read_text().splitlines()) == 2


def test_child_processes_end_with_their_run(project, tmp_path) -> None:
    """A run ends with its main process or at the time limit, and its children end with it."""
    agent = CHILD + "if question == 'q0': time.sleep(60)\n"
    made = project(
        old=same("1", tasks=2), new=same("1", tasks=2), agent=agent, settings="timeout_s: 1\n"
    )
    hel = start(made, "--yes", "--json")

    output, progress = hel.communicate(timeout=20)

    # Standard output is one JSON object, although the agent prints noise.
    result = json.loads(output)
    assert "noise" not in output + progress
    assert (result["new"]["timeouts"], result["new"]["correct"]) == (1, 1)
    assert (result["old"]["timeouts"], result["old"]["correct"]) == (1, 1)
    assert len(made.starts()) == 4
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


@pytest.mark.parametrize("gone", [["stdout"], ["stdout", "stderr"]])
def test_a_result_that_nobody_reads_is_no_verdict(project, tmp_path, gone) -> None:
    """The edit is better, but the reader of a pipe has left. Python would end with 1 or 120."""
    made = project(old=same("0"), new=same("1"))
    hel = start(made, "--yes", "--json")
    for name in gone:
        getattr(hel, name).close()

    if "stderr" not in gone:
        assert "could not be written" in hel.stderr.read()

    assert hel.wait(timeout=20) == 2
    assert copies(tmp_path) == []


def test_without_a_terminal_hel_prints_the_plan_and_stops(project, tmp_path) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))

    output, plan = start(made).communicate(timeout=10)

    assert output == ""
    assert "Changed files (1): script.json" in plan
    assert "To approve: hel check --yes" in plan
    assert made.starts() == []
    assert copies(tmp_path) == []
    assert not (made.root / ".hel").exists()
