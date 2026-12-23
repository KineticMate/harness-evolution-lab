"""Run both versions of the agent on every task (ADR-0022)."""

from __future__ import annotations

import _thread
import errno
import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Generator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from queue import SimpleQueue
from typing import Any, Literal, NamedTuple

from hel.check.settings import JSON, Settings, Task
from hel.check.versions import Versions, delete_tree, environment

Status = Literal[
    "answered", "crash", "timeout", "no_valid_answer", "reported_error", "service_failure"
]

ORDER_SEED = 1729
SERVICE_FAILURE = 75  # the exit code
STDERR_READ = 65536
# No more processes, open files or memory. That says nothing about the agent.
SYSTEM_LIMITS = (errno.EAGAIN, errno.EMFILE, errno.ENFILE, errno.ENOMEM)

# After a carriage return, as progress messages use it, a terminal starts the line again.
_OBJECT_START = re.compile(r"(?:^|(?<=\r))[ \t]*(?=\{)", re.MULTILINE)
_REST_OF_LINE = re.compile(r"[ \t\r]*$", re.MULTILINE)


@dataclass(frozen=True)
class RunRecord:
    task: str
    repeat: int
    attempt: int  # 1 when a service failure repeated the pair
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


def run_pairs(
    pairs: list[Pair], settings: Settings, versions: Versions
) -> Generator[RunRecord, None, None]:
    """Run ``parallel`` tasks at a time and return each run as soon as it has finished.

    Close the generator when something else goes wrong. That ends the runs in progress.
    """
    workers = _Workers(pairs, settings, versions)
    count = min(settings.parallel, len({pair.task.id for pair in pairs}))
    try:
        for _ in range(count):
            # Not threading.Thread: when a signal interrupts its start(), the new thread can wait
            # for ever, and HEL with it.
            _thread.start_new_thread(workers.work, ())
        while count:
            finished = workers.finished.get()
            if isinstance(finished, RunRecord):
                yield finished
            elif finished is None:
                count -= 1
            else:
                raise finished
    finally:
        try:
            workers.stop()
        except KeyboardInterrupt:
            workers.stop()
            raise


class _Stopped(Exception):
    """HEL ended this run itself, so it is not a result."""


class _Workers:
    """Threads that take pairs from one list.

    Python gives every signal to the main thread, so Ctrl-C never interrupts the start of a run.
    A run starts and is noted under one lock, and ``stop`` takes the same lock. After that no run
    can start, and every started one is known.
    """

    def __init__(self, pairs: list[Pair], settings: Settings, versions: Versions) -> None:
        self.command = shlex.split(settings.agent)
        self.timeout_s = settings.timeout_s
        self.versions = versions
        self.waiting = list(pairs)
        self.tasks: set[str] = set()  # in progress
        self.groups: set[int] = set()  # process groups in progress
        self.stopped = False
        self.changed = threading.Condition()
        # At its end each thread adds None.
        self.finished: SimpleQueue[RunRecord | Exception | None] = SimpleQueue()

    def work(self) -> None:
        try:
            while pair := self._take():
                try:
                    self._run_pair(pair)
                finally:
                    with self.changed:
                        self.tasks.remove(pair.task.id)
                        self.changed.notify()
        except _Stopped:
            pass
        except Exception as exc:
            self.finished.put(exc)
        finally:
            self.finished.put(None)

    def stop(self) -> None:
        """End every run in progress and wait until its folder is deleted."""
        with self.changed:
            self.stopped = True
            for group in self.groups:
                _kill(group)
            self.changed.wait_for(lambda: not self.tasks)

    def _take(self) -> Pair | None:
        """The next pair. Two runs of one task never happen at the same time.

        When only tasks in progress are left, the threads that run them also do the rest.
        """
        with self.changed:
            free = (pair for pair in self.waiting if pair.task.id not in self.tasks)
            pair = None if self.stopped else next(free, None)
            if pair:
                self.waiting.remove(pair)
                self.tasks.add(pair.task.id)
            return pair

    def _run_pair(self, pair: Pair) -> None:
        """Run both versions, also when the first one reports a service failure. Then repeat both,
        once."""
        task = pair.task
        for attempt in (0, 1):
            service_failed = False
            for position, version in enumerate(pair.order):
                number = 4 * pair.number + 2 * attempt + position
                # One level deeper, because all runs would share the folder that `..` leads to.
                place = self.versions.home / "runs" / str(number) / "project"
                try:
                    source = getattr(self.versions, version)
                    shutil.copytree(source, place, symlinks=True, copy_function=self._copy)
                    outcome = self._run(place / self.versions.folder, task)
                finally:
                    delete_tree(place.parent)
                passed = outcome.status == "answered" and _equal(outcome.output, task.expected)
                record = RunRecord(
                    task.id, pair.repeat, attempt, version, passed=passed, **outcome._asdict()
                )
                self.finished.put(record)
                service_failed |= outcome.status == "service_failure"
            if not service_failed:
                return

    def _copy(self, source: str, target: str) -> None:
        # The copy of a large project takes long, and Ctrl-C should not wait for it.
        if self.stopped:
            raise _Stopped
        shutil.copy2(source, target)

    def _run(self, folder: Path, task: Task) -> _Outcome:
        request = json.dumps({"input": task.input, "metadata": task.metadata}).encode()
        # Files, not pipes: a child process that keeps a pipe open would hide the end of the run.
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                with self.changed:
                    if self.stopped:
                        raise _Stopped
                    process = subprocess.Popen(
                        self.command,
                        cwd=folder,
                        # A program that trusts PWD would load the user's own files.
                        env=environment() | {"PWD": str(folder)},
                        stdin=subprocess.PIPE,
                        stdout=stdout,
                        stderr=stderr,
                        start_new_session=True,
                    )
                    self.groups.add(process.pid)
            except OSError as exc:
                if exc.errno in SYSTEM_LIMITS:
                    raise
                return _Outcome("crash", error=f"the command did not start: {exc}")
            timed_out = False
            with process:
                try:
                    process.communicate(request, timeout=self.timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                finally:
                    with self.changed:
                        self.groups.remove(process.pid)
                        _kill(process.pid)
            if self.stopped:
                raise _Stopped
            stdout.seek(0)
            answer = _find_answer(_Text(stdout.read(), "utf-8", "replace"))
            skipped = max(0, stderr.seek(0, os.SEEK_END) - STDERR_READ)
            stderr.seek(skipped)
            end = stderr.read().decode("utf-8", "replace")
            if skipped:
                # The rest of the first line can be the end of a secret that nobody would recognise.
                end = end.partition("\n")[2]
        if timed_out:
            return _Outcome("timeout", error=f"no end within {self.timeout_s:g} s", stderr=end)
        error = answer and answer.get("error")
        text = error if isinstance(error, str) else json.dumps(error)
        said = "" if error is None else f": {text}"
        if process.returncode == SERVICE_FAILURE:
            reason = f"exit code {SERVICE_FAILURE}, a service failure{said}"
            return _Outcome("service_failure", error=reason, stderr=end)
        if process.returncode != 0:
            return _Outcome("crash", error=f"exit code {process.returncode}{said}", stderr=end)
        if answer is None:
            reason = 'no valid answer: no JSON object with "output" or "error" on a line of its own'
            return _Outcome("no_valid_answer", error=reason, stderr=end)
        if error is not None:
            return _Outcome("reported_error", error=text, stderr=end)
        return _Outcome("answered", answer["output"])


def _kill(group: int) -> None:
    # The group outlives its first process. macOS answers EPERM for a dead group.
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal.SIGKILL)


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
