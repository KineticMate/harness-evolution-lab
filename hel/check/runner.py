"""Run both versions of the agent on every task (ADR-0022)."""

from __future__ import annotations

import _thread
import json
import os
import random
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any, Literal, NamedTuple

from hel.check.copies import delete_tree, shortened
from hel.check.cost import Costs, units, usd
from hel.check.disk import WATCH_S, copy_file, require_space
from hel.check.environment import (
    SYSTEM_LIMITS,
    CopyEnvironment,
    kill_group,
    kill_session,
    last_lines,
)
from hel.check.settings import JSON, CheckError, Settings, Task

Status = Literal[
    "answered", "crash", "timeout", "no_valid_answer", "reported_error", "service_failure"
]

ORDER_SEED = 1729
SERVICE_FAILURE = 75  # the exit code
GRACE_S = 3  # for a run that HEL ends, to stop what it started elsewhere
STDERR_READ = 65536
INPUT_SHOWN = 60
OUTPUT_SHOWN = 200
SCORER_RESULT = (
    'it must print a JSON object such as {"pass": true}, {"pass": null} without a grade or '
    '{"pass": false, "broken_rules": ["name"]} as the last thing, on a line of its own'
)
SCRIPT_ADVICE = {
    "scorer": "The script must also accept a run without an answer, where `output` is null.",
    "reset": "The next run would start from an unknown state, so the check ends here.",
}

# After a carriage return, as progress messages use it, a terminal starts the line again.
_OBJECT_START = re.compile(r"(?:^|(?<=\r))[ \t]*(?=\{)", re.MULTILINE)
_REST_OF_LINE = re.compile(r"[ \t\r]*$", re.MULTILINE)
_REST_OF_TEXT = re.compile(r"\s*\Z")
_WITH_NAN = json.JSONDecoder()


@dataclass(frozen=True)
class RunRecord:
    task: str
    repeat: int
    attempt: int  # 1 when a service failure repeated the pair
    version: str
    status: Status
    passed: bool | None  # None for an answer that the scorer has no grade for
    broken_rules: list[str]  # the critical rules that the scorer reported
    output: Any
    error: str | None
    stderr: str  # the end of it, for failed runs only
    cost_usd: float | None  # what the agent reported
    seconds: float  # from the start of the agent command to its end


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
    seconds: float = 0


# Whether the run passed, None without a grade, and the critical rules that it broke.
_Score = tuple[bool | None, list[str]]


class _Outcome(NamedTuple):
    status: Status
    output: Any = None
    error: str | None = None
    stderr: str = ""
    cost_usd: float | None = None
    seconds: float = 0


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
    pairs: list[Pair],
    settings: Settings,
    home: Path,
    environments: dict[str, CopyEnvironment],
    clean: Callable[[str], str],
    costs: Costs,
) -> Generator[RunRecord, None, None]:
    """Run ``parallel`` tasks at a time and return each run as soon as it has finished. ``clean``
    replaces secrets in what an error message shows. ``costs`` counts what the runs cost.

    Close the generator when something else goes wrong. That ends the runs in progress.
    """
    workers = _Workers(pairs, settings, home, environments, clean, costs)
    count = min(settings.parallel, len({pair.task.id for pair in pairs}))
    try:
        for _ in range(count):
            # Not threading.Thread: when a signal interrupts its start(), the new thread can wait
            # for ever, and HEL with it.
            _thread.start_new_thread(workers.work, ())
        while count:
            require_space(home)
            try:
                finished = workers.finished.get(timeout=WATCH_S)
            except Empty:
                continue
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


class CostLimit(CheckError):
    """The check ends like after Ctrl-C."""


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
        clean: Callable[[str], str],
        costs: Costs,
    ) -> None:
        self.settings = settings
        self.home = home
        self.environments = environments
        self.clean = clean
        self.costs = costs
        self.waiting = list(pairs)
        self.tasks: set[str] = set()  # in progress
        self.runs = 0  # in progress, from the permission to start until the result is out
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
                        self.changed.notify_all()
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
                kill_group(group, signal.SIGTERM)
            self.changed.wait_for(lambda: not self.groups, GRACE_S)
            for group in self.groups:
                kill_group(group, signal.SIGKILL)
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
                with self._within_limit():
                    outcome, (passed, broken_rules) = self._run(task, version, number)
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

    @contextmanager
    def _within_limit(self) -> Iterator[None]:
        """Wait until one more run fits the cost limit. Runs in progress can turn out cheaper than
        HEL must expect. Without one nothing can make room any more, and nobody would end the wait.
        """
        with self.changed:
            while not (self.stopped or self.costs.allow()):
                if not self.runs:
                    raise CostLimit(
                        "The check has reached its cost limit of "
                        f"{usd(self.costs.limit or 0, exact=True)}: another run can cost "
                        f"{usd(self.costs.highest or 0)}."
                    )
                self.changed.wait()
            if self.stopped:
                raise _Stopped
            self.runs += 1
        try:
            yield
        finally:
            with self.changed:
                self.runs -= 1
                self.changed.notify_all()

    def _run(self, task: Task, version: str, number: int) -> tuple[_Outcome, _Score]:
        """One run with its reset and its scoring. These two share a folder where no agent ever
        runs. It is fresh for each run, because a file left there could decide about the next one.
        """
        scripts: AbstractContextManager[object] = nullcontext()
        if self.settings.reset or self.settings.scorer:
            scripts = self._folder("scripts", number, self.environments["new"])
        with scripts:
            if self.settings.reset:
                ended = self._run_script("reset", number, None)
                if ended.error:
                    raise self._failure("reset", task, number, ended)
            environment = self.environments[version]
            with self._folder("runs", number, environment) as place:
                outcome = self._run_agent(environment, place, task)
                return outcome, self._score(task, version, outcome, number)

    def _place(self, kind: Literal["runs", "scripts"], number: int) -> Path:
        # One level deeper, because all runs would share the folder that `..` leads to.
        return self.home / kind / str(number) / "project"

    @contextmanager
    def _folder(
        self, kind: Literal["runs", "scripts"], number: int, environment: CopyEnvironment
    ) -> Iterator[Path]:
        """A fresh working folder that exists as long as something needs it."""
        if self.stopped:
            raise _Stopped
        place = self._place(kind, number)
        try:
            environment.make_working_folder(place, self._copy)
            yield place
        finally:
            delete_tree(place.parent)

    def _copy(self, source: str, target: str) -> None:
        # The copy of a large project takes long, and Ctrl-C should not wait for it. Nothing can
        # interrupt the one call that copies a whole folder on macOS.
        if self.stopped:
            raise _Stopped
        copy_file(source, target)

    def _as_original(self, text: str, number: int) -> str:
        """What a run or its scripts printed, with the paths that the user knows."""
        for place in (self._place("runs", number), self._place("scripts", number)):
            text = self.environments["new"].as_original(text, place)
        return text

    def _score(self, task: Task, version: str, outcome: _Outcome, number: int) -> _Score:
        answered = outcome.status == "answered"
        if self.settings.scorer is None:
            return answered and equal(outcome.output, task.expected), []
        run = {
            "id": task.id,
            "input": task.input,
            "expected": task.expected,
            "metadata": task.metadata,
            "output": outcome.output,
            "error": outcome.error,
            "folder": str(self._place("runs", number) / self.environments[version].folder),
        }
        ended = self._run_script("scorer", number, run)
        score = None if ended.error else _read_score(ended.stdout)
        if score is None:
            if not ended.error:
                printed = f"{ended.stderr}\n{ended.stdout}"
                ended = ended._replace(error=SCORER_RESULT, stderr=printed)
            judged = self._judged(version, outcome, number)
            raise self._failure("scorer", task, number, ended, *judged)
        passed, rules = score
        return passed if answered else False, [self._as_original(rule, number) for rule in rules]

    def _run_script(self, name: str, number: int, request: dict[str, Any] | None) -> _Ended:
        """The reset or the scorer, always the current one, also for a run of the old version."""
        return self._start(self.environments[name], self._place("scripts", number), request)

    def _failure(
        self, name: str, task: Task, number: int, ended: _Ended, *details: str
    ) -> CheckError:
        named = f"{task.id} {shortened(json.dumps(task.input, ensure_ascii=False), INPUT_SHOWN)}"
        message = (
            f"The {self.environments[name].user} failed for task {named}: {ended.error}. This does "
            f"not count against the agent. {SCRIPT_ADVICE[name]}"
        )
        printed = last_lines(self._shown(ended.stderr, number))
        lines = [self._as_original(message, number), printed, *details]
        return CheckError("\n".join(filter(None, lines)))

    def _judged(self, version: str, outcome: _Outcome, number: int) -> list[str]:
        """What the scorer failed on. Often that is the first run of an agent that does not start,
        and then the error of the agent is the one to correct."""
        run = f"It judged a run of the {version} version"
        if outcome.status == "answered":
            output = self._shown(json.dumps(outcome.output, ensure_ascii=False), number)
            return [f"{run} with the output {shortened(output, OUTPUT_SHOWN)}"]
        error = self._shown(outcome.error or "", number)
        return [
            f"{run} without an answer: {error}",
            last_lines(self._shown(outcome.stderr, number)),
        ]

    def _shown(self, text: str, number: int) -> str:
        """The same without secrets, for a message. Cut it only after that."""
        return self.clean(self._as_original(text, number))

    def _run_agent(self, environment: CopyEnvironment, place: Path, task: Task) -> _Outcome:
        request = {"input": task.input, "metadata": task.metadata}
        ended = self._start(environment, place, request, is_agent=True)
        answer = _last_object(
            ended.stdout, lambda value: "output" in value or value.get("error") is not None
        )
        # A run that failed after its answer has a cost too.
        cost = answer.get("cost_usd") if answer else None
        with self.changed:
            self.costs.report(cost)
            self.changed.notify_all()
        return _outcome(ended, answer)._replace(
            cost_usd=None if units(cost) is None else cost, seconds=ended.seconds
        )

    def _start(
        self,
        environment: CopyEnvironment,
        place: Path,
        request: dict[str, Any] | None,
        *,
        is_agent: bool = False,
    ) -> _Ended:
        """Run the command and stop everything that it leaves in its session."""
        sent = b"" if request is None else json.dumps(request).encode()
        # Files, not pipes: a child process that keeps a pipe open would hide the end of the run.
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                with self.changed:
                    if self.stopped:
                        raise _Stopped
                    self.costs.started += is_agent
                    began = time.monotonic()
                    process = subprocess.Popen(
                        environment.words(place),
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
                    seconds = round(time.monotonic() - began, 3)
                    if timed_out:
                        kill_group(process.pid, signal.SIGTERM)
                    if timed_out or self.stopped:
                        _wait_for_group(process)
                    with self.changed:
                        self.groups.remove(process.pid)
                        kill_group(process.pid, signal.SIGKILL)
                        self.changed.notify_all()
                    kill_session(process.pid)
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
            late = f"no end within {self.settings.timeout_s:g} s"
            return _Ended(late, None, True, printed, end, seconds)
        error = f"exit code {process.returncode}" if process.returncode else None
        return _Ended(error, process.returncode, False, printed, end, seconds)


def _wait_for_group(process: subprocess.Popen[bytes]) -> None:
    """Its first process can be a shell, which ends before the agent that it started."""
    deadline = time.monotonic() + GRACE_S
    while (process.poll() is None or kill_group(process.pid, 0)) and time.monotonic() < deadline:
        time.sleep(0.02)


def _outcome(ended: _Ended, answer: dict[str, Any] | None) -> _Outcome:
    if ended.code is None:
        status: Status = "timeout" if ended.timed_out else "crash"
        return _Outcome(status, error=ended.error, stderr=ended.stderr)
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
        # Often the agent prints its answer as plain text. The user then has to see it.
        printed = f"\nInstead, it printed:\n{ended.stdout}" if ended.stdout.strip() else ""
        return _Outcome("no_valid_answer", error=reason, stderr=ended.stderr + printed)
    if error is not None:
        return _Outcome("reported_error", error=text, stderr=ended.stderr)
    return _Outcome("answered", answer["output"])


def _read_score(printed: str) -> _Score | None:
    """The result that the scorer printed, or None if there is no valid one.

    It must be the last thing. When the result itself is not readable, an object before the end can
    be a part of it, such as one of several checks, and pass where the whole does not.
    """
    result = _last_object(printed, lambda value: "pass" in value, _REST_OF_TEXT)
    if result is None:
        return None
    passed, rules = result["pass"], result.get("broken_rules", [])
    if (
        (passed is None or isinstance(passed, bool))
        and isinstance(rules, list)
        and all(isinstance(rule, str) and rule.strip() for rule in rules)
    ):
        return passed, rules
    return None


def _last_object(
    text: str, is_wanted: Callable[[dict[str, Any]], bool], rest: re.Pattern[str] = _REST_OF_LINE
) -> dict[str, Any] | None:
    """The last JSON object of the wanted kind. It starts on its own line and can span lines.
    ``rest`` is what can follow it."""
    found, position = None, 0
    while match := _OBJECT_START.search(text, position):
        try:
            value, position = _decode(text, match.end())
        except (ValueError, RecursionError):
            position = match.end() + 1
            continue
        if rest.match(text, position) and is_wanted(value):
            found = value
    return found


def _decode(text: str, start: int) -> tuple[dict[str, Any], int]:
    """The JSON object at this place, and its end. Python prints an unknown price as NaN, which is
    no JSON value. The answer next to it still counts, so NaN is allowed there and nowhere else."""
    try:
        return JSON.raw_decode(text, start)
    except ValueError:
        value, end = _WITH_NAN.raw_decode(text, start)
        json.dumps(value | {"cost_usd": None}, allow_nan=False)
        return value, end


def equal(left: Any, right: Any) -> bool:
    """Equal as JSON values, without the outer spaces of text."""
    if isinstance(left, str) and isinstance(right, str):
        return left.strip() == right.strip()
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(equal, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(equal(left[k], right[k]) for k in left)
    # In Python True equals 1. In JSON they are different values.
    return isinstance(left, bool) == isinstance(right, bool) and bool(left == right)
