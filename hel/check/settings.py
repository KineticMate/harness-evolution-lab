"""``hel.yaml`` and the task file. A mistake names its line, before anything runs."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import yaml

from hel.check.cost import HIGHEST_PRICE, units

SETTINGS_FILE = "hel.yaml"
EXAMPLE = """\
Put this in hel.yaml, next to your agent:

  agent: python3 agent.py    # reads one task as JSON on standard input
  tasks: tasks.jsonl

With `agent: agent.py:ask` HEL calls the Python function ask(task), and what it returns is the
output. Write one task per line in tasks.jsonl:

  {"input": "What is 2 + 2?", "expected": "4"}

For this task the agent gets {"input": "What is 2 + 2?", "metadata": {}} and prints
{"output": "4"} on a line of its own. With exit code 75 it says that a service it needs is
unavailable. A verdict needs at least 8 different tasks.

Two more settings are commands of your own. `scorer: python3 judge.py` decides instead of
`expected`. For each run it gets JSON with id, input, expected, metadata, output, error and folder,
the place where the run happened. At its end it prints {"pass": true} or
{"pass": false, "broken_rules": ["name"]}. If it has no grade for an answer, it prints
{"pass": null}, and HEL names the tasks that need one. After a failed run, output is null.
`reset: python3 reset.py` restores the state outside the project before every run.

The agent can say what a run cost: {"output": "4", "cost_usd": 0.002}. If it cannot,
`cost_per_run_usd: 0.002` declares it. With `cost_limit_usd: 5` HEL starts no run that could bring
the cost of all runs above 5 USD.

Commit the project, edit the agent and run `hel check` again. `hel check --old main` compares with
the commit where your work left main. `hel check --old-file PATH --new-file PATH` compares two
versions of one file, also without git."""

# The operating system counts the wait in milliseconds, with 31 bits.
MAX_TIMEOUT_S = 2_000_000

TASK_KEYS = ("input", "expected", "id", "group", "category", "metadata")


class CheckError(Exception):
    """The check ends without a verdict. The message is for the user."""


@dataclass(frozen=True)
class Settings:
    agent: str
    tasks: str
    scorer: str | None = None
    reset: str | None = None
    cost_limit_usd: float | None = None
    cost_per_run_usd: float | None = None
    runs: int = 3
    parallel: int = 4
    timeout_s: float = 300


@dataclass(frozen=True)
class Task:
    id: str
    group: str
    input: Any
    metadata: dict[str, Any]
    expected: Any  # None when it is missing, which only a scorer allows
    category: str | None


def load_settings(folder: Path) -> Settings:
    path = folder / SETTINGS_FILE

    def fail(line: int, reason: str) -> NoReturn:
        raise CheckError(f"{path}, line {line}: {reason}")

    try:
        values, lines = _read_settings(path, fail)
    except FileNotFoundError:
        raise CheckError(f"There is no {SETTINGS_FILE} in {folder}.\n\n{EXAMPLE}") from None
    known = Settings.__dataclass_fields__
    for name, line in lines.items():
        if name not in known:
            fail(line, f"unknown setting {name!r}. The settings are: {', '.join(known)}")
    for name in ("agent", "tasks"):
        if name not in values:
            fail(1, f"{name!r} is missing")
    for name in ("runs", "parallel"):
        if name in values and (type(values[name]) is not int or values[name] < 1):
            fail(lines[name], f"{name!r} must be a whole number of at least 1")
    timeout_s = values.get("timeout_s", Settings.timeout_s)
    if type(timeout_s) not in (int, float) or not 0 < timeout_s <= MAX_TIMEOUT_S:
        limits = f"above 0 and at most {MAX_TIMEOUT_S}"
        fail(lines["timeout_s"], f"'timeout_s' must be a number {limits}")
    if "cost_limit_usd" in values and not units(values["cost_limit_usd"]):
        limits = f"above 0 and below {HIGHEST_PRICE}"
        fail(lines["cost_limit_usd"], f"'cost_limit_usd' must be a number {limits}, such as 2.50")
    if "cost_per_run_usd" in values and units(values["cost_per_run_usd"]) is None:
        limits = f"of at least 0 and below {HIGHEST_PRICE}"
        fail(
            lines["cost_per_run_usd"],
            f"'cost_per_run_usd' must be a number {limits}, such as 0.005",
        )
    for name in ("agent", "scorer", "reset"):
        function = function_of(values.get(name, ""))
        if function and name != "agent":
            fail(lines[name], f"only 'agent' can name a function. Write `python3 {function[0]}`")
        if function and not (folder / function[0]).is_file():
            fail(lines[name], f"there is no file {function[0]}")
    if not (folder / values["tasks"]).is_file():
        fail(lines["tasks"], f"there is no task file {values['tasks']}")
    if "reset" in values:
        # Runs at the same time would erase each other's state.
        values.setdefault("parallel", 1)
    return Settings(**values)


def load_old_settings(path: Path) -> dict[str, Any]:
    """The settings of the old version. They can come from another version of HEL, so only the
    texts must be valid. Empty without a settings file."""

    def fail(line: int, reason: str) -> NoReturn:
        raise CheckError(
            f"The {SETTINGS_FILE} of the old version, line {line}: {reason}. HEL cannot tell how "
            "the old version starts and which file holds its expected answers. Name another old "
            "version with --old."
        )

    try:
        return _read_settings(path, fail)[0]
    except FileNotFoundError:
        return {}


def _read_settings(
    path: Path, fail: Callable[[int, str], NoReturn]
) -> tuple[dict[str, Any], dict[str, int]]:
    """The settings and the line of each one."""
    try:
        text = path.read_text(encoding="utf-8")
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        values = yaml.safe_load(text)
    except UnicodeDecodeError:
        fail(1, "the file is not UTF-8 text")
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        fail(mark.line + 1 if mark else 1, getattr(exc, "problem", None) or str(exc))
    if not isinstance(node, yaml.MappingNode):
        fail(1, "the file must hold settings, such as `agent: python3 agent.py`")
    lines: dict[str, int] = {}
    for key, _ in node.value:
        line = key.start_mark.line + 1
        if key.value in lines:
            fail(line, f"{key.value!r} is set twice")
        lines[key.value] = line
    for name in ("agent", "tasks", "scorer", "reset"):
        if name in values and (not isinstance(values[name], str) or not values[name].strip()):
            fail(lines[name], f"{name!r} must be text")
    for name in ("agent", "scorer", "reset"):
        try:
            shlex.split(values.get(name, ""))
        except ValueError as exc:
            fail(lines[name], f"{name!r} is not a complete command: {exc}")
    return values, lines


def function_of(agent: str) -> tuple[str, str] | None:
    """The file and the name in `agent.py:ask`. None for a command."""
    words = shlex.split(agent)
    named = re.fullmatch(r"(.+\.py):(\w+)", words[0]) if len(words) == 1 else None
    return (named[1], named[2]) if named else None


def _no_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not a JSON value")


# Python also reads NaN and Infinity, which are no JSON values. NaN never equals itself.
JSON = json.JSONDecoder(parse_constant=_no_constant)


def load_tasks(path: Path, scorer: str | None) -> list[Task]:
    tasks: list[Task] = []
    lines: dict[str, int] = {}

    def fail(line: int, reason: str) -> NoReturn:
        raise CheckError(f"{path}, line {line}: {reason}")

    def text(line: int, row: dict[str, Any], key: str) -> str:
        value = row[key]
        if type(value) not in (str, int) or value == "":
            fail(line, f"{key!r} must be text")
        return str(value)

    # Not str.splitlines(): JSON text may contain other line separators, such as U+2028.
    for number, raw in enumerate(path.read_bytes().split(b"\n"), start=1):
        if not raw.strip():
            continue
        try:
            row = JSON.decode(raw.decode("utf-8-sig"))
        except UnicodeDecodeError:
            fail(number, "the line is not UTF-8 text")
        except (ValueError, RecursionError) as exc:
            fail(number, f"the line is not valid JSON: {exc}")
        if not isinstance(row, dict):
            fail(number, "a task must be a JSON object")
        for key in row:
            if key not in TASK_KEYS:
                fail(number, f"unknown key {key!r}. The keys are: {', '.join(TASK_KEYS)}")
        if "input" not in row:
            fail(number, "'input' is missing")
        if "expected" not in row and not scorer:
            fail(number, "'expected' is missing. Only a `scorer` in hel.yaml can judge without it")
        metadata = row.get("metadata", {})
        if not isinstance(metadata, dict):
            fail(number, "'metadata' must be a JSON object")
        category = text(number, row, "category") if "category" in row else None
        if "id" in row:
            name = text(number, row, "id")
            if name in lines:
                fail(number, f"the id {name!r} is already used in line {lines[name]}")
        else:
            name = _digest([row["input"], metadata])
            if name in lines:
                fail(number, f"this is the same task as line {lines[name]}")
        lines[name] = number
        # Tasks with the same input are one situation and count once as evidence.
        group = text(number, row, "group") if "group" in row else "input " + _digest(row["input"])
        tasks.append(Task(name, group, row["input"], metadata, row.get("expected"), category))
    if not tasks:
        fail(1, "the file has no tasks")
    return tasks


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]
