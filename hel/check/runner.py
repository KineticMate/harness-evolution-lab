"""Run both versions of the agent on every task, one run at a time (ADR-0022)."""

from __future__ import annotations

import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NamedTuple

from hel.check.settings import JSON, Settings, Task
from hel.check.versions import Versions, delete_tree, environment

Status = Literal["answered", "crash", "timeout", "no_valid_answer", "reported_error"]

ORDER_SEED = 1729
STDERR_READ = 65536

# After a carriage return, as progress messages use it, a terminal starts the line again.
_OBJECT_START = re.compile(r"(?:^|(?<=\r))[ \t]*(?=\{)", re.MULTILINE)
_REST_OF_LINE = re.compile(r"[ \t\r]*$", re.MULTILINE)


@dataclass(frozen=True)
class RunRecord:
    task: str
    repeat: int
    version: str
    status: Status
    passed: bool
    output: Any
    error: str | None
    stderr: str  # the end of it, for failed runs only


@dataclass(frozen=True)
class Pair:
    """The two runs of one task that are compared with each other."""

    number: int
    repeat: int
    task: Task
    order: tuple[str, str]


class _Text(str):
    """Text without line numbers. Each JSON error counts the lines before it, and an agent that
    prints many lines such as ``{'step': 1}`` would keep HEL busy for minutes."""

    def count(self, *_: object) -> int:
        return 0


class _Outcome(NamedTuple):
    status: Status
    output: Any = None
    error: str | None = None
    stderr: str = ""


def plan_pairs(runs: int, tasks: list[Task]) -> list[Pair]:
    """All pairs in the order in which they start: the first run of every task comes first."""
    rounds = [(repeat, task) for repeat in range(runs) for task in tasks]
    old_first = [number % 2 == 0 for number in range(len(rounds))]
    random.Random(ORDER_SEED).shuffle(old_first)
    return [
        Pair(number, repeat, task, ("old", "new") if old_first[number] else ("new", "old"))
        for number, (repeat, task) in enumerate(rounds)
    ]


def run_pairs(pairs: list[Pair], settings: Settings, versions: Versions) -> Iterator[RunRecord]:
    command = shlex.split(settings.agent)
    for pair in pairs:
        for position, version in enumerate(pair.order):
            place = versions.home / "runs" / str(2 * pair.number + position)
            shutil.copytree(getattr(versions, version), place, symlinks=True)
            outcome = _run(command, place / versions.folder, pair.task, settings.timeout_s)
            delete_tree(place)
            passed = outcome.status == "answered" and _equal(outcome.output, pair.task.expected)
            yield RunRecord(pair.task.id, pair.repeat, version, passed=passed, **outcome._asdict())


def _run(command: list[str], folder: Path, task: Task, timeout_s: float) -> _Outcome:
    request = json.dumps({"input": task.input, "metadata": task.metadata}).encode()
    # Files, not pipes: a child process that keeps a pipe open would hide the end of the run.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            process = subprocess.Popen(
                command,
                cwd=folder,
                # A program that trusts PWD would load the user's own files.
                env=environment() | {"PWD": str(folder)},
                stdin=subprocess.PIPE,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
        except OSError as exc:
            return _Outcome("crash", error=f"the command did not start: {exc}")
        timed_out = False
        with process:
            try:
                process.communicate(request, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                # The group outlives its first process. macOS answers EPERM for a dead group.
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)
        stdout.seek(0)
        answer = _find_answer(_Text(stdout.read(), "utf-8", "replace"))
        skipped = max(0, stderr.seek(0, os.SEEK_END) - STDERR_READ)
        stderr.seek(skipped)
        end = stderr.read().decode("utf-8", "replace")
        if skipped:
            # The rest of the first line can be the end of a secret that nobody would recognise.
            end = end.partition("\n")[2]
    if timed_out:
        return _Outcome("timeout", error=f"no end within {timeout_s:g} s", stderr=end)
    if process.returncode != 0:
        return _Outcome("crash", error=f"exit code {process.returncode}", stderr=end)
    if answer is None:
        reason = 'no valid answer: no JSON object with "output" or "error" on a line of its own'
        return _Outcome("no_valid_answer", error=reason, stderr=end)
    if (error := answer.get("error")) is not None:
        text = error if isinstance(error, str) else json.dumps(error)
        return _Outcome("reported_error", error=text, stderr=end)
    return _Outcome("answered", answer["output"])


def _find_answer(text: str) -> dict[str, Any] | None:
    """The last JSON object with an answer. It starts on its own line and can span lines."""
    answer, position = None, 0
    while match := _OBJECT_START.search(text, position):
        try:
            value, position = JSON.raw_decode(text, match.end())
        except (ValueError, RecursionError):
            position = match.end() + 1
            continue
        if _REST_OF_LINE.match(text, position) and (
            "output" in value or value.get("error") is not None
        ):
            answer = value
    return answer


def _equal(left: Any, right: Any) -> bool:
    """Equal as JSON values, without the outer spaces of text."""
    if isinstance(left, str) and isinstance(right, str):
        return left.strip() == right.strip()
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_equal, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_equal(left[k], right[k]) for k in left)
    # In Python True equals 1. In JSON they are different values.
    return isinstance(left, bool) == isinstance(right, bool) and bool(left == right)
