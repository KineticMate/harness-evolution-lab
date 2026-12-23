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


def find_entry(command: str, copy: Path, folder: str, root: Path) -> Entry | None:
    """The file of this copy that the command starts, if the command names one and it is there."""

    def entry(name: str, word: int, is_module: bool = False) -> Entry | None:
        found = [path for path in places(name, copy, folder, root) if (copy / path).is_file()]
        return Entry(found[0], word, is_module) if found else None

    if function := function_of(command):
        return entry(function[0], 0)
    before, words = split_runner(shlex.split(command))
    if not words:
        return None
    program = os.path.basename(words[0])
    if not INTERPRETER.fullmatch(program):
        # Without a slash the system looks for a program in PATH, and `uv run` for a script here.
        named = os.sep in words[0] or ("uv" in before and words[0].endswith(".py"))
        return entry(words[0], len(before)) if named else None
    rest = iter(enumerate(words[1:], len(before) + 1))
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


def files_named(command: str, copy: Path, folder: str, root: Path) -> set[str]:
    """Every file of this copy that a word of the command names, such as `--rules=rules.md`."""
    words = shlex.split(command)
    names = words + [word.partition("=")[2] for word in words if "=" in word]
    found = {path for name in names for path in places(name, copy, folder, root)}
    if entry := find_entry(command, copy, folder, root):
        found.add(entry.path)
    return {path for path in found if (copy / path).is_file()}


def places(name: str, copy: Path, folder: str, root: Path) -> list[str]:
    """Where this name leads in a copy, from the root of the project: a link and what is behind it.
    Empty when that lies outside the project."""
    if os.path.isabs(name):
        path = copy / os.path.relpath(os.path.realpath(name), root)
    else:
        path = copy / folder / name
    targets = dict.fromkeys((path.parent.resolve() / path.name, path.resolve()))
    return [str(target.relative_to(copy)) for target in targets if target.is_relative_to(copy)]
