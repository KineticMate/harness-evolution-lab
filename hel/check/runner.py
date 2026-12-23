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
from typing import Any, Literal

from hel.check.settings import JSON, Settings, Task
from hel.check.versions import Versions, delete_tree, environment

Status = Literal["answered", "crash", "timeout", "no_valid_answer", "reported_error"]

ORDER_SEED = 1729

_OBJECT_START = re.compile(r"^[ \t]*(?=\{)", re.MULTILINE)
_REST_OF_LINE = re.compile(r"[ \t\r]*$", re.MULTILINE)


@dataclass(frozen=True)
class RunRecord:
    task: str
    repeat: int
    version: str
    status: Status
    passed: bool
    output: Any


def run_all(settings: Settings, tasks: list[Task], versions: Versions) -> Iterator[RunRecord]:
    command = shlex.split(settings.agent)
    pairs = [(repeat, task) for repeat in range(settings.runs) for task in tasks]
    old_first = [number % 2 == 0 for number in range(len(pairs))]
    random.Random(ORDER_SEED).shuffle(old_first)
    for number, (repeat, task) in enumerate(pairs):
        order = ("old", "new") if old_first[number] else ("new", "old")
        for position, version in enumerate(order):
            place = versions.home / "runs" / str(2 * number + position)
            shutil.copytree(getattr(versions, version), place, symlinks=True)
            status, output = _run(command, place / versions.folder, task, settings.timeout_s)
            delete_tree(place)
            passed = status == "answered" and _equal(output, task.expected)
            yield RunRecord(task.id, repeat, version, status, passed, output)


def _run(command: list[str], folder: Path, task: Task, timeout_s: float) -> tuple[Status, Any]:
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
        except OSError:
            return "crash", None
        with process:
            try:
                process.communicate(request, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                return "timeout", None
            finally:
                # The group outlives its first process. macOS answers EPERM for a dead group.
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)
        if process.returncode != 0:
            return "crash", None
        stdout.seek(0)
        answer = _find_answer(stdout.read().decode("utf-8", "replace"))
    if answer is None:
        return "no_valid_answer", None
    if answer.get("error") is not None:
        return "reported_error", None
    return "answered", answer["output"]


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
