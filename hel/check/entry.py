"""Which files of the project a command names, and above all the one that it starts.

HEL does not guess. For a command such as ``make agent`` there is no entry file.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import NamedTuple

from hel.check.settings import function_of

PYTHON = re.compile(r"python[\d.]*")
# Programs that run the file named after their options.
INTERPRETER = re.compile(r"(python|node|bun|tsx|ts-node|ruby|perl|php|bash|sh|zsh)[\d.]*")
# Options of `node` that take the next word.
NODE_OPTIONS = ("-r", "--require", "--import", "--loader", "--env-file", "-C", "--conditions")
# Programs that start a command in the environment of the project: `uv run python agent.py`.
PROJECT_RUNNERS = ("uv", "poetry", "pipenv", "pdm")
# Options of `uv run`, with the number of words that each one takes.
UV_OPTIONS = {
    **dict.fromkeys(("--no-sync", "--frozen", "--locked", "--offline", "--active", "--quiet"), 1),
    **dict.fromkeys(("--with", "--extra", "--group", "--python", "-p", "--env-file"), 2),
}


class Place(NamedTuple):
    """Where a command starts: a folder in a copy of the project."""

    copy: Path
    folder: str  # from the root of the project
    root: Path  # the project itself


class Entry(NamedTuple):
    path: str  # from the root of the project
    word: int  # the word of the command that names it
    is_module: bool = False


def split_runner(words: list[str]) -> tuple[list[str], list[str]]:
    """`env A=1 uv run python agent.py` in two parts: the first four words and the rest."""
    count = 0
    if words[:1] == ["env"]:
        count = next((n for n, word in enumerate(words[1:], 1) if "=" not in word), len(words))
    if words[count + 1 : count + 2] == ["run"] and words[count] in PROJECT_RUNNERS:
        runner, count = words[count], count + 2
        while runner == "uv" and words[count:] and words[count] in UV_OPTIONS:
            count += UV_OPTIONS[words[count]]
    return words[:count], words[count:]


def python_option(option: str) -> tuple[str, str, str]:
    """`-Xdev` as flags without a value, the letter of an option with a value, and the value."""
    flags, kind, value = re.findall(r"(?s)^(--.*|-[^mcWX]*)([mcWX]?)(.*)", option)[0]
    return flags, kind, value


def find_entry(command: str, place: Place) -> Entry | None:
    """The file of this copy that the command starts, if the command names one and it is there."""

    def entry(name: str, word: int, is_module: bool = False) -> Entry | None:
        found = [path for path in paths_of(name, place) if (place.copy / path).is_file()]
        return Entry(found[0], word, is_module) if found else None

    if function := function_of(command):
        return entry(function[0], 0)
    before, words = split_runner(shlex.split(command))
    first = len(before)
    if "uv" in before and words and (words[0].startswith("-") or words[0].endswith(".py")):
        # `uv run agent.py` and `uv run -m pkg.mod` start Python themselves.
        words, first = ["python", *words], first - 1
    if not words:
        return None
    program = os.path.basename(words[0])
    if not INTERPRETER.fullmatch(program):
        # Without a slash the system looks for a program in PATH, and not for a file here.
        return entry(words[0], first) if os.sep in words[0] else None
    rest = iter(enumerate(words[1:], first + 1))
    for number, word in rest:
        if not word.startswith("-"):
            return entry(word, number) or entry(f"{word}/__main__.py", number)
        takes_next = program == "node" and word in NODE_OPTIONS
        if PYTHON.fullmatch(program):
            _, kind, value = python_option(word)
            if kind == "m" and not value:
                number, module = next(rest, (0, ""))
                path = module.replace(".", "/")
                return entry(f"{path}.py", number, True) or entry(
                    f"{path}/__main__.py", number, True
                )
            if kind in ("m", "c"):
                return None
            takes_next = bool(kind) and not value
        if takes_next:
            next(rest, None)
    return None


def with_entry(command: str, entry: Entry, path: str) -> str | None:
    """The command with this file, from the folder where it starts, in place of its entry file.
    None if the command cannot name it."""
    words = shlex.split(command)
    function = function_of(command)
    if (function or entry.is_module) and not path.endswith(".py"):
        return None
    if function:
        name = f"{path}:{function[1]}"
    elif entry.is_module:
        name = path.removesuffix(".py").removesuffix("/__main__").replace("/", ".")
        if not all(part.isidentifier() for part in name.split(".")):
            return None
    else:
        # Without a slash the system would look for a program in PATH.
        name = f"./{path}" if "/" in words[entry.word] and "/" not in path else path
    words[entry.word] = name
    return shlex.join(words)


def files_named(command: str, place: Place) -> set[str]:
    """Every file of this copy that a word of the command names, such as `--rules=rules.md`."""
    words = shlex.split(command)
    names = words + [word.partition("=")[2] for word in words if "=" in word]
    found = {path for name in names for path in paths_of(name, place)}
    if entry := find_entry(command, place):
        found.add(entry.path)
    return {path for path in found if (place.copy / path).is_file()}


def paths_of(name: str, place: Place) -> list[str]:
    """Where this name leads in a copy, from the root of the project: a link and what is behind it.
    Empty when that lies outside the project."""
    copy, folder, root = place
    if os.path.isabs(name):
        path = copy / os.path.relpath(os.path.realpath(name), root)
    else:
        path = copy / folder / name
    targets = dict.fromkeys((path.parent.resolve() / path.name, path.resolve()))
    return [str(target.relative_to(copy)) for target in targets if target.is_relative_to(copy)]
