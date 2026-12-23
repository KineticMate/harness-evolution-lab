"""Run both versions of the agent on every task (ADR-0022)."""

from __future__ import annotations

import _thread
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from queue import SimpleQueue
from typing import Any, Literal, NamedTuple

from hel.check.environment import ERROR_LINES, SYSTEM_LIMITS, CopyEnvironment, kill_group
from hel.check.settings import JSON, CheckError, Settings, Task
from hel.check.versions import delete_tree

Status = Literal[
    "answered", "crash", "timeout", "no_valid_answer", "reported_error", "service_failure"
]

ORDER_SEED = 1729
SERVICE_FAILURE = 75  # the exit code
STDERR_READ = 65536
SCORER_RESULT = (
    'it must print a JSON object such as {"pass": true} or {"pass": false, "broken_rules": '
    '["name"]} on a line of its own'
)
SCRIPT_ADVICE = {
    "scorer": "The script must also accept a run without an answer, where `output` is null.",
    "reset command": "The next run would start from an unknown state, so the check ends here.",
}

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
    broken_rules: list[str]  # the critical rules that the scorer reported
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


class _Ended(NamedTuple):
    """What a command left behind."""

    error: str | None  # None with exit code 0
    code: int | None = None  # None when it did not start or did not end in time
    timed_out: bool = False
    stdout: str = ""
    stderr: str = ""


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
    pairs: list[Pair], settings: Settings, home: Path, environments: dict[str, CopyEnvironment]
) -> Generator[RunRecord, None, None]:
    """Run ``parallel`` tasks at a time and return each run as soon as it has finished.

    Close the generator when something else goes wrong. That ends the runs in progress.
    """
    workers = _Workers(pairs, settings, home, environments)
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

    def __init__(
        self,
        pairs: list[Pair],
        settings: Settings,
        home: Path,
        environments: dict[str, CopyEnvironment],
    ) -> None:
        self.settings = settings
        self.home = home
        self.environments = environments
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
                kill_group(group)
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
                if self.settings.reset:
                    self._run_script("reset command", self.settings.reset, task, number, None)
                environment = self.environments[version]
                with self._folder("runs", number, environment) as place:
                    outcome = self._run_agent(environment, place, task)
                    passed, broken_rules = self._score(task, outcome, number)
                outcome = outcome._replace(
                    error=outcome.error and self._as_original(outcome.error, number),
                    stderr=self._as_original(outcome.stderr, number),
                )
                record = RunRecord(
                    task.id,
                    pair.repeat,
                    attempt,
                    version,
                    passed=passed,
                    broken_rules=broken_rules,
                    **outcome._asdict(),
                )
                self.finished.put(record)
                service_failed |= outcome.status == "service_failure"
            if not service_failed:
                return

    def _place(self, kind: Literal["runs", "scripts"], number: int) -> Path:
        # One level deeper, because all runs would share the folder that `..` leads to.
        return self.home / kind / str(number) / "project"

    @contextmanager
    def _folder(
        self, kind: Literal["runs", "scripts"], number: int, environment: CopyEnvironment
    ) -> Iterator[Path]:
        """A fresh working folder that exists as long as something needs it."""
        place = self._place(kind, number)
        try:
            environment.make_working_folder(place, self._copy)
            yield place
        finally:
            delete_tree(place.parent)

    def _copy(self, source: str, target: str) -> None:
        # The copy of a large project takes long, and Ctrl-C should not wait for it.
        if self.stopped:
            raise _Stopped
        shutil.copy2(source, target)

    def _as_original(self, text: str, number: int) -> str:
        """What a run or its scripts printed, with the paths that the user knows."""
        for place in (self._place("runs", number), self._place("scripts", number)):
            text = self.environments["new"].as_original(text, place)
        return text

    def _score(self, task: Task, outcome: _Outcome, number: int) -> tuple[bool, list[str]]:
        """Whether the run passed, and the critical rules that it broke."""
        answered = outcome.status == "answered"
        if self.settings.scorer is None:
            return answered and _equal(outcome.output, task.expected), []
        run = {
            "id": task.id,
            "input": task.input,
            "expected": task.expected,
            "metadata": task.metadata,
            "output": outcome.output,
            "error": outcome.error,
            "folder": str(self._place("runs", number) / self.environments["new"].folder),
        }
        ended = self._run_script("scorer", self.settings.scorer, task, number, run)
        result = _last_object(ended.stdout, lambda value: "pass" in value) or {}
        passed, rules = result.get("pass"), result.get("broken_rules", [])
        if not (
            isinstance(passed, bool)
            and isinstance(rules, list)
            and all(isinstance(rule, str) and rule.strip() for rule in rules)
        ):
            raise self._failure("scorer", task, number, ended._replace(error=SCORER_RESULT))
        return answered and passed, [self._as_original(rule, number) for rule in rules]

    def _run_script(
        self, name: str, command: str, task: Task, number: int, request: dict[str, Any] | None
    ) -> _Ended:
        """Run the scorer or the reset command, always the current one, where no agent ever runs.

        Each time in a fresh folder. What one of them leaves behind, also while other tasks run at
        the same time, would otherwise decide about another run.
        """
        environment = self.environments["new"]
        with self._folder("scripts", number, environment) as place:
            ended = self._start(command, environment, place, request)
        if ended.error:
            raise self._failure(name, task, number, ended)
        return ended

    def _failure(self, name: str, task: Task, number: int, ended: _Ended) -> CheckError:
        named = f"{task.id} {json.dumps(task.input, ensure_ascii=False)[:60]}"
        message = (
            f"The {name} failed for task {named}: {ended.error}. This does not count against the "
            f"agent. {SCRIPT_ADVICE[name]}"
        )
        lines = [message, *ended.stderr.splitlines()[-ERROR_LINES:]]
        return CheckError(self._as_original("\n".join(lines), number))

    def _run_agent(self, environment: CopyEnvironment, place: Path, task: Task) -> _Outcome:
        request = {"input": task.input, "metadata": task.metadata}
        ended = self._start(self.settings.agent, environment, place, request)
        if ended.code is None:
            status: Status = "timeout" if ended.timed_out else "crash"
            return _Outcome(status, error=ended.error, stderr=ended.stderr)
        answer = _last_object(
            ended.stdout, lambda value: "output" in value or value.get("error") is not None
        )
        error = answer and answer.get("error")
        text = error if isinstance(error, str) else json.dumps(error)
        said = "" if error is None else f": {text}"
        if ended.code == SERVICE_FAILURE:
            reason = f"{ended.error}, a service failure{said}"
            return _Outcome("service_failure", error=reason, stderr=ended.stderr)
        if ended.error:
            return _Outcome("crash", error=ended.error + said, stderr=ended.stderr)
        if answer is None:
            reason = 'no valid answer: no JSON object with "output" or "error" on a line of its own'
            return _Outcome("no_valid_answer", error=reason, stderr=ended.stderr)
        if error is not None:
            return _Outcome("reported_error", error=text, stderr=ended.stderr)
        return _Outcome("answered", answer["output"])

    def _start(
        self,
        command: str,
        environment: CopyEnvironment,
        place: Path,
        request: dict[str, Any] | None,
    ) -> _Ended:
        """Run one command and stop everything that it leaves in its process group."""
        sent = b"" if request is None else json.dumps(request).encode()
        # Files, not pipes: a child process that keeps a pipe open would hide the end of the run.
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                with self.changed:
                    if self.stopped:
                        raise _Stopped
                    process = subprocess.Popen(
                        environment.command(command, place),
                        cwd=place / environment.folder,
                        env=environment.variables(place),
                        stdin=subprocess.PIPE,
                        stdout=stdout,
                        stderr=stderr,
                        start_new_session=True,
                    )
                    self.groups.add(process.pid)
            except OSError as exc:
                if exc.errno in SYSTEM_LIMITS:
                    raise
                return _Ended(f"the command did not start: {exc}")
            timed_out = False
            with process:
                try:
                    process.communicate(sent, self.settings.timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                finally:
                    with self.changed:
                        self.groups.remove(process.pid)
                        kill_group(process.pid)
            if self.stopped:
                raise _Stopped
            stdout.seek(0)
            printed = _Text(stdout.read(), "utf-8", "replace")
            skipped = max(0, stderr.seek(0, os.SEEK_END) - STDERR_READ)
            stderr.seek(skipped)
            end = stderr.read().decode("utf-8", "replace")
            if skipped:
                # The rest of the first line can be the end of a secret that nobody would recognise.
                end = end.partition("\n")[2]
        if timed_out:
            return _Ended(f"no end within {self.settings.timeout_s:g} s", None, True, printed, end)
        error = f"exit code {process.returncode}" if process.returncode else None
        return _Ended(error, process.returncode, False, printed, end)


def _last_object(text: str, is_wanted: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
    """The last JSON object of the wanted kind. It starts on its own line and can span lines."""
    found, position = None, 0
    while match := _OBJECT_START.search(text, position):
        try:
            value, position = JSON.raw_decode(text, match.end())
        except (ValueError, RecursionError):
            position = match.end() + 1
            continue
        if _REST_OF_LINE.match(text, position) and is_wanted(value):
            found = value
    return found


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
