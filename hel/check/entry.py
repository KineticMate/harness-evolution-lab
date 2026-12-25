"""Which files of the project a command names, and above all the one that it starts.

For a command such as ``make agent`` there is no entry file.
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

    def holds(self, path: str) -> bool:
        """Whether this path from the root lies in the folder."""
        return not self.folder or path.startswith(f"{self.folder}/")

    def path_in(self, other: Place, path: str) -> str:
        """The path that a command with the same words means when it starts in the other place."""
        words = os.path.relpath(path, self.folder or ".")
        return os.path.normpath(os.path.join(other.folder, words))


class Entry(NamedTuple):
    """A file that a command names."""

    path: str  # from the root of the project
    word: int  # the word of the command that names it
    modules: str | None = None  # for `-m`, where Python looks, from the folder of the command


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

    def entry(name: str, word: int, modules: str | None = None) -> Entry | None:
        found = _files_of(os.path.join(modules or "", name), place)
        return Entry(found[0], word, modules) if found else None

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
                set_here = dict(word.partition("=")[::2] for word in before)
                # An installed project often has its packages in `src`.
                folders = ["", *set_here.get("PYTHONPATH", "").split(os.pathsep), "src"]
                names = (f"{path}.py", f"{path}/__main__.py")
                found = (entry(name, number, folder) for folder in folders for name in names)
                return next(filter(None, found), None)
            if kind in ("m", "c"):
                return None
            takes_next = bool(kind) and not value
        if takes_next:
            next(rest, None)
    return None


def with_entry(command: str, entry: Entry, path: str) -> str | None:
    """The command with this file, from the folder where it starts, in place of the one that it
    names. None if the command cannot name it."""
    words = shlex.split(command)
    word = words[entry.word]
    function = function_of(command)
    if (function or entry.modules is not None) and not path.endswith(".py"):
        return None
    if function:
        name = f"{path}:{function[1]}"
    elif entry.modules is not None:
        path = os.path.relpath(path, entry.modules or ".")
        name = path.removesuffix(".py").removesuffix("/__main__").replace("/", ".")
        if not all(part.isidentifier() for part in name.split(".")):
            return None
    else:
        option = word[: word.find("=") + 1]
        # Without a slash the system would look for a program in PATH.
        name = option + (f"./{path}" if "/" in word and "/" not in path else path)
    words[entry.word] = name
    return shlex.join(words)


def files_named(command: str, place: Place) -> list[Entry]:
    """Every file of this copy that the command names: first its entry file, and then words such
    as `rules.md` and `--rules=rules.md`."""
    entry = find_entry(command, place)
    found = [entry] if entry else []
    for number, word in enumerate(shlex.split(command)):
        if entry is None or number != entry.word:
            names = (word, word.partition("=")[2])
            found += [Entry(path, number) for name in names for path in _files_of(name, place)[:1]]
    return found


def _files_of(name: str, place: Place) -> list[str]:
    # Not Path.is_file(), which fails for a word with a whole prompt.
    return [path for path in paths_of(name, place) if os.path.isfile(place.copy / path)]


def paths_of(name: str, place: Place) -> list[str]:
    """Where this name leads in a copy, from the root of the project: a link and what is behind it.
    Empty when that lies outside the project."""
    copy, folder, root = place
    if os.path.isabs(name):
        path = copy / os.path.relpath(os.path.realpath(name), root)
    else:
        path = copy / folder / name

    def real(path: Path) -> Path:
        path = path.resolve()
        # A link with a full path leads out of the copy, to the user's own file.
        return (copy / path.relative_to(root)).resolve() if path.is_relative_to(root) else path

    targets = dict.fromkeys((real(path.parent) / path.name, real(path)))
    return [str(target.relative_to(copy)) for target in targets if target.is_relative_to(copy)]
