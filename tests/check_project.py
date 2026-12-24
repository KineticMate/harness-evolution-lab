"""A temporary git repository with a small scripted agent, for the tests of ``hel check``."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

# One character per repeat of a task says what the agent does. The log lies outside the
# project, because a run cannot see what earlier runs left in their folders.
AGENT = """
import json, os, pathlib, sys, time

task = json.load(sys.stdin)
script = json.loads(pathlib.Path("script.json").read_text())
log = pathlib.Path(os.environ["AGENT_LOG"])
line = script["version"] + " " + task["input"]
repeat = log.read_text().splitlines().count(line) if log.exists() else 0
with log.open("a") as out:
    out.write(line + "\\n")
step = script["steps"][task["input"]][repeat]
if step.isupper():  # The same as the small letter, or right or wrong, after breaking a rule.
    pathlib.Path("broken").touch()
    step = {"R": "1", "W": "0"}.get(step, step.lower())
if step == "c":
    sys.exit("the agent crashed")
if step == "s":
    print("the quota is used up", file=sys.stderr)
    sys.exit(75)
if step == "t":
    time.sleep(60)
if step in "ex":
    print(json.dumps({"error": "the agent gave up"}))
    if step == "x":
        sys.exit("the agent crashed")
elif step != "n":
    print(json.dumps({"output": "right" if step == "1" else "wrong"}))
"""

# A step of this agent is the object that it prints, apart from "exit", "sleep" before the answer
# and "hang" after it. The log says when a run starts and ends.
PRINTING_AGENT = """
import json, os, pathlib, sys, time
question = json.load(sys.stdin)["input"]
script = json.loads(pathlib.Path("script.json").read_text())
line = script["version"] + " " + question
path = pathlib.Path(os.environ["AGENT_LOG"])
def log(event):
    with path.open("a") as file:
        file.write(f"{line} {event}\\n")
repeat = path.read_text().count(line + " start") if path.exists() else 0
log("start")
step = script["steps"][question][repeat]
code = step.pop("exit", 0)
hang = step.pop("hang", 0)
time.sleep(step.pop("sleep", 0))
if step:
    print(json.dumps(step), flush=True)
time.sleep(hang)
log("end")
sys.exit(code)
"""


def disk_usage(_: object) -> SimpleNamespace:
    """In place of shutil.disk_usage, because no test may depend on the disk of the computer. The
    file `free` next to the log says how many bytes are free, and an agent can write it too."""
    file = Path(os.environ["AGENT_LOG"]).with_name("free")
    return SimpleNamespace(free=int(file.exists() and file.read_text() or 10**12))


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class Project:
    def __init__(self, root: Path, log: Path) -> None:
        self.root = root
        self.log = log

    def git(self, *args: str) -> str:
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args]
        return subprocess.run(
            command, cwd=self.root, check=True, capture_output=True, text=True
        ).stdout

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "work")

    def script(self, version: str, steps: dict[str, str]) -> None:
        self.write("script.json", json.dumps({"version": version, "steps": steps}))

    def before_git(self, command: str, script: str) -> str:
        """Make a git that runs this shell script first when HEL calls the command, and return the
        folder to put first in PATH."""
        folder = self.log.with_name("bin")
        folder.mkdir()
        (folder / "git").write_text(
            f'#!/bin/sh\ncase " $* " in *" {command} "*)\n{script}\nesac\n'
            f'exec "{shutil.which("git")}" "$@"\n'
        )
        (folder / "git").chmod(0o755)
        return str(folder)

    def starts(self) -> list[str]:
        """Every run of the scripted agent in order, as "version input"."""
        return self.log.read_text().splitlines() if self.log.exists() else []


def tasks_text(rows: list[dict[str, object]]) -> str:
    return "".join(json.dumps(row) + "\n" for row in rows)


def make_project(
    root: Path,
    old: dict[str, str],
    new: dict[str, str],
    *,
    tasks: list[dict[str, object]] | None = None,
    agent: str = AGENT,
    runs: int | None = None,
    settings: str = "",
) -> Project:
    """Commit the agent with the steps of ``old``, then edit it to the steps of ``new``."""
    root.mkdir(parents=True)
    project = Project(root.resolve(), root.parent.resolve() / "agent.log")
    project.git("init", "-q", "-b", "main")
    runs = runs or len(next(iter(old.values())))
    project.write(
        "hel.yaml",
        f"agent: {sys.executable} -S agent.py\ntasks: tasks.jsonl\nruns: {runs}\n{settings}",
    )
    project.write(
        "tasks.jsonl", tasks_text(tasks or [{"input": q, "expected": "right"} for q in old])
    )
    project.write("agent.py", agent)
    project.script("old", old)
    project.commit()
    project.script("new", new)
    return project


def same(steps: str, tasks: int = 8) -> dict[str, str]:
    return {f"q{i}": steps for i in range(tasks)}


def snapshot(folder: Path) -> dict[str, tuple]:
    """Every file with its content, mode and time of the last change."""
    state = {}
    for path in sorted(folder.rglob("*")):
        if ".hel" not in path.relative_to(folder).parts:
            stat = path.lstat()
            content = path.read_bytes() if path.is_file() else b""
            state[str(path)] = (stat.st_mode, stat.st_mtime_ns, content)
    return state
