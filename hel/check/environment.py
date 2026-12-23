"""The environment of a copy: every command of a version uses the packages and the files of its own
working folder (ADR-0022).

A virtual environment, a link or an ``.env`` file can hold full paths into the user's folder.
Without a repair both versions would run the code that lies there. After the repair HEL asks the
project's Python where it loads the project from, and stops before the first run if that is not the
working folder.
"""

from __future__ import annotations

import ast
import errno
import json
import mmap
import os
import re
import shlex
import shutil
import signal
import subprocess
import zipfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property
from importlib.metadata import distributions
from pathlib import Path, PurePath
from typing import Any, NamedTuple
from urllib.parse import quote, unquote

from hel.check.project_side import ANSWER_MARK
from hel.check.settings import SETTINGS_FILE, CheckError, function_of
from hel.check.versions import delete_tree, terminal_variables

ENVIRONMENT_NAMES = (".venv", "venv", "env")
# Often thousands of folders, and no files of the user.
INSTALLED = {".git", "node_modules", "site-packages"}
# Places inside a project that hold a copy of its source, and not the source.
BUILT = re.compile(
    r"(^|/)(site-packages|dist-packages|node_modules|build/(lib|bdist|__editable__)[^/]*)(/|$)"
)
TEXT_START = 8192  # a binary file has a zero byte near its start
# No more processes, open files or memory. That says nothing about the agent.
SYSTEM_LIMITS = (errno.EAGAIN, errno.EMFILE, errno.ENFILE, errno.ENOMEM)

PROJECT_SIDE = Path(__file__).with_name("project_side.py")
ANSWER_TIMEOUT_S = 60
ERROR_LINES = 10
PYTHON = re.compile(r"python[\d.]*")
# Programs that start a command in the environment of the project: `uv run python agent.py`.
PROJECT_RUNNERS = ("uv", "poetry", "pipenv", "pdm")
# Options of `uv run`, with the number of words that each one takes.
UV_OPTIONS = {
    **dict.fromkeys(("--no-sync", "--frozen", "--locked", "--offline", "--active", "--quiet"), 1),
    **dict.fromkeys(("--with", "--extra", "--group", "--python", "-p", "--env-file"), 2),
}
INLINE_PACKAGES = re.compile(rb"^# /// script\s*$", re.MULTILINE)
# The files in which a project names the package that it installs.
PACKAGE_FILES = {"pyproject.toml", "setup.cfg", "setup.py", "PKG-INFO"}
PACKAGE_NAME = re.compile(r"""\bname\s*[=:]\s*["']?([\w.-]+)""", re.IGNORECASE)

ADVICE = (
    "Nothing was run. HEL can change this only without the options -I and -E of Python. A plain "
    "editable install in a virtual environment inside the project, such as .venv, avoids it."
)


class CopyEnvironment:
    """Working folders of one version, and what a command needs to start in one of them."""

    def __init__(self, version: str, original: Path, copy: Path, folder: str) -> None:
        self.version = version
        self.original = original
        self.copy = copy
        self.folder = folder  # where commands start, from the root of the project
        self.virtual = _virtual_environment(copy, folder)
        self._spellings = _spellings(original)
        self._written = tuple(self._forms(original))
        self._pattern = _pattern(self._written, original)
        # Found once, because a search in each working folder would take longer than most runs.
        self._links: dict[str, str] = {}
        self._texts: list[str] = []
        # Other files that hold a path into the original folder. They stay as they are.
        self.others: list[str] = []
        self._find_paths()
        # The environment in the project can also be a link to a folder outside.
        self.shares_packages = self.virtual is None or not (
            self.virtual in self._links or (copy / self.virtual).resolve().is_relative_to(copy)
        )
        # First in PYTHONPATH, from the root of the project. See check_own_files.
        self.source_folders: list[str] = []

    def make_working_folder(
        self, place: Path, copy_function: Callable[[str, str], object] = shutil.copy2
    ) -> None:
        shutil.copytree(self.copy, place, symlinks=True, copy_function=copy_function)
        repair = self._repair_to(place)
        for name, target in self._links.items():
            (place / name).unlink()
            (place / name).symlink_to(repair(target))
        for name in self._texts:
            path = place / name
            text, mode = os.fsdecode(path.read_bytes()), path.stat().st_mode
            # Never write into the old file: it can be a link to a file outside the copy.
            path.unlink()
            path.write_bytes(os.fsencode(repair(text)))
            path.chmod(mode)

    def command(self, command: str, place: Path) -> list[str]:
        repair = self._repair_to(place)
        if function := function_of(command):
            file = Path(place, self.folder, repair(function[0])).resolve()
            folder, package = _import_place(file, place)
            python = self._python(place)
            return [python, str(PROJECT_SIDE), "call", str(folder), package, str(file), function[1]]
        return list(map(repair, shlex.split(command)))

    def _python(self, place: Path) -> str:
        """The interpreter for a function."""
        if self.virtual:
            return str(place / self.virtual / "bin" / "python")
        path = self.variables(place)["PATH"]
        python = shutil.which("python3", path=path) or shutil.which("python", path=path)
        if python is None:
            raise CheckError("`agent` names a Python function, and there is no Python to call it.")
        return python

    def variables(self, place: Path) -> dict[str, str]:
        """The variables of the terminal, as they must be for a command in this working folder."""
        repair = self._repair_to(place)
        found = {name: repair(value) for name, value in terminal_variables().items()}
        # A program that trusts PWD would load the user's own files.
        found["PWD"] = str(place / self.folder)
        # `uv run` would install the project in every working folder or in a shared environment.
        found["UV_NO_SYNC"] = "1"
        if self.virtual:
            virtual = place / self.virtual
            for name in ("PYTHONHOME", "__PYVENV_LAUNCHER__"):  # They lead to another Python.
                found.pop(name, None)
            found["VIRTUAL_ENV"] = found["UV_PROJECT_ENVIRONMENT"] = str(virtual)
            found["PATH"] = os.pathsep.join([str(virtual / "bin"), found.get("PATH", os.defpath)])
        if self.source_folders:
            folders = [str(place / folder) for folder in self.source_folders]
            found["PYTHONPATH"] = os.pathsep.join(
                folders + [path for path in [found.get("PYTHONPATH")] if path]
            )
        return found

    def python_start(self, agent: str, place: Path) -> _PythonStart:
        if function_of(agent):
            python, _, _, folder, *_ = self.command(agent, place)
            return _PythonStart([python], Path(folder), True)
        search_path = self.variables(place)["PATH"]
        return _python_start(self.command(agent, place), place / self.folder, search_path)

    def ask(self, agent: str, place: Path, names: list[str]) -> _Answer:
        """Where the Python of the agent loads these modules from, in one working folder."""
        start = self.python_start(agent, place)
        command = [*start.python, str(PROJECT_SIDE), "modules", str(start.first), str(start.always)]
        failure = f"The {self.version} version does not start:"
        try:
            with subprocess.Popen(
                command,
                cwd=place / self.folder,
                env=self.variables(place),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            ) as process:
                try:
                    output, errors = process.communicate(
                        "\n".join(names).encode(), ANSWER_TIMEOUT_S
                    )
                finally:
                    kill_group(process.pid)
        except subprocess.TimeoutExpired:
            raise CheckError(f"{failure} no answer within {ANSWER_TIMEOUT_S} s") from None
        except OSError as exc:
            if exc.errno in SYSTEM_LIMITS:
                raise
            raise CheckError(f"{failure} {exc}") from None
        _, mark, text = output.decode("utf-8", "replace").rpartition(ANSWER_MARK)
        if not mark:
            last = "\n".join(errors.decode("utf-8", "replace").splitlines()[-ERROR_LINES:])
            raise CheckError(f"{failure} exit code {process.returncode}\n{last}")
        answer = _Answer(place=place, first=start.first, **ast.literal_eval(text))
        for path in (Path(answer.prefix), start.first):
            real = path.resolve()
            if any(p.exists() and p.samefile(self.original) for p in (real, *real.parents)):
                raise CheckError(
                    f"The {self.version} version starts in your project folder and not in its own "
                    f"copy: {path}. Write a relative path in hel.yaml."
                )
        return answer

    @cached_property
    def modules(self) -> dict[str, list[str]]:
        """The modules with which an import of the project's code can start: each name with its
        places in the project. What lies inside a package loads from the place of the package."""
        modules: dict[str, list[str]] = {}
        for folder, names, files in os.walk(self.copy):
            if "pyvenv.cfg" in files:
                names.clear()
                continue
            place = PurePath(folder).relative_to(self.copy)
            names[:] = [n for n in names if n[0] != "." and not BUILT.search(str(place / n))]
            packages = [n for n in names if os.path.isfile(os.path.join(folder, n, "__init__.py"))]
            names[:] = [name for name in names if name not in packages]
            for name in (*packages, *(file for file in files if file.endswith(".py"))):
                # Not a link: what it leads to has a place of its own or is not in the project.
                if name != "__init__.py" and not os.path.islink(os.path.join(folder, name)):
                    parts = (*place.parts, name.removesuffix(".py"))
                    # Any folder on the way can be the one on the search path.
                    for start in range(len(parts)):
                        if all(part.isidentifier() for part in parts[start:]):
                            places = modules.setdefault(".".join(parts[start:]), [])
                            places.append(str(place / name))
        return modules

    def misplaced(self, answer: _Answer) -> dict[str, str]:
        """The modules of this version that load from elsewhere, each with that place."""
        return {
            name: found[0]
            for name, found in answer.found.items()
            if found and name in self.modules and self.is_elsewhere(answer, found)
        }

    def is_elsewhere(self, answer: _Answer, found: list[str]) -> bool:
        """Not in the working folder, and still a module of the project."""
        return not all(map(answer.is_own, found)) and not self._is_foreign(answer, found[0])

    def _is_foreign(self, answer: _Answer, path: str) -> bool:
        """A module of Python or of another package that only has the same name, such as `tests`."""
        packages, _, inside = path.rpartition("-packages/")
        if not packages:
            return path.startswith(answer.library + os.sep)
        line = re.compile(f"^{re.escape(inside)}[/.]", re.MULTILINE)
        for package in distributions(path=[f"{packages}-packages"]):
            if line.search(package.read_text("RECORD") or ""):
                url = json.loads(package.read_text("direct_url.json") or "{}").get("url", "")
                url = self._repair_to(answer.place)(unquote(url))
                return not (
                    url.startswith(f"file://{answer.place}")
                    or _normal(package.name) in self._package_names
                )
        return False

    @cached_property
    def _package_names(self) -> set[str]:
        """The names under which the project can be installed."""
        names: set[str] = set()
        for folder, folders, files in os.walk(self.copy):
            if "pyvenv.cfg" in files:
                folders.clear()
                continue
            folders[:] = [name for name in folders if name not in INSTALLED]
            for file in PACKAGE_FILES.intersection(files):
                text = Path(folder, file).read_text(encoding="utf-8", errors="replace")
                names.update(map(_normal, PACKAGE_NAME.findall(text)))
        return names

    def source_folder(self, name: str, found: str) -> str:
        """The folder that must be on the search path so that this module loads from here."""
        same = os.path.relpath(os.path.realpath(found), self.original)
        if same.startswith("..") or BUILT.search(same) or not (self.copy / same).exists():
            same = min(self.modules[name], key=lambda path: (path.count("/"), path))
        return str(PurePath(same).parents[name.count(".")])

    def _find_paths(self) -> None:
        environments: tuple[str, ...] = ()
        settings = os.path.join(self.folder, SETTINGS_FILE)
        for folder, names, files in os.walk(self.copy):
            if ".git" in names:
                names.remove(".git")
            if "pyvenv.cfg" in files:
                environments += (os.path.join(folder, ""),)
            in_environment = os.path.join(folder, "").startswith(environments)
            place = PurePath(folder).relative_to(self.copy)
            installed = not INSTALLED.isdisjoint(place.parts)
            for name in (*names, *files):
                path, is_link = os.path.join(folder, name), False
                if os.path.islink(path):
                    is_link, target = True, os.readlink(path)
                    if self._pattern.search(os.fsencode(target)):
                        self._links[str(place / name)] = target
                        continue
                repaired = in_environment or (not installed and name.startswith(".env"))
                skipped = installed or is_link or str(place / name) == settings
                if (repaired or not skipped) and self.holds_path(path):
                    (self._texts if repaired else self.others).append(str(place / name))

    def holds_path(self, path: str | Path) -> bool:
        """Whether a text file holds a path into the original folder."""
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as file:
            start = file.read(TEXT_START)
            if not start or b"\0" in start:
                return False
            with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as text:
                # The first test alone would do for most files, and it is much faster.
                return (
                    any(text.find(form) >= 0 for form in self._written)
                    and self._pattern.search(text) is not None
                    and text.find(b"\0") < 0
                )

    def _repair_to(self, place: Path) -> Callable[[str], str]:
        forms = self._forms(place)

        def repair(text: str) -> str:
            return os.fsdecode(self._pattern.sub(lambda match: forms[match[0]], os.fsencode(text)))

        return repair

    def _forms(self, target: Path) -> dict[bytes, bytes]:
        """Each way in which a file can write the original folder, with the same way for
        ``target``: as it is, in a URL and in quotes."""
        forms: dict[bytes, bytes] = {}
        for write in (str, quote, lambda path: json.dumps(path)[1:-1]):
            for spelling in self._spellings:
                forms.setdefault(os.fsencode(write(spelling)), os.fsencode(write(str(target))))
        return forms


class _NotVerified(Exception):
    """HEL has no way to ask where the code of the agent comes from. The message is the reason."""


@dataclass(frozen=True)
class _Answer:
    """What the Python of one version said in a working folder."""

    place: Path
    first: Path  # the folder that the command puts first on the search path
    python: str
    version: str
    prefix: str
    library: str  # the modules of Python itself
    found: dict[str, list[str] | None]  # the places of each module

    def is_own(self, path: str) -> bool:
        inside = self.shown(os.path.realpath(path))
        return not os.path.isabs(inside) and not BUILT.search(inside)

    def shown(self, path: str) -> str:
        return path.removeprefix(f"{self.place}/")


def check_own_files(
    environments: dict[str, CopyEnvironment], agent: str, home: Path
) -> dict[str, Any]:
    """Make sure that each version loads its own files, before the first run costs anything."""
    places = {version: home / "runs" / version / "project" for version in environments}

    def ask() -> dict[str, _Answer]:
        return {
            version: environment.ask(agent, places[version], names)
            for version, environment in environments.items()
        }

    try:
        for environment in environments.values():
            environment.python_start(agent, environment.copy)  # Before the time for the copies.
        for version, environment in environments.items():
            environment.make_working_folder(places[version])
        names = sorted({name for version in environments.values() for name in version.modules})
        answers = ask()
        wrong = _misplaced(environments, answers)
        if any(wrong.values()):
            for version, environment in environments.items():
                folders = {environment.source_folder(*module) for module in wrong[version].items()}
                environment.source_folders = sorted(folders)
            before, answers = answers, ask()
            _require_own_files(environments, wrong, before, answers)
    except _NotVerified as exc:
        return {"verified": False, "reason": str(exc)}
    finally:
        for place in places.values():
            delete_tree(place.parent)
    doubt = _doubt(environments, answers)
    return {
        "verified": doubt is None,
        "reason": doubt,
        **{
            version: {
                "python": answer.shown(answer.python),
                "version": answer.version,
                "pythonpath": environments[version].source_folders,
            }
            for version, answer in answers.items()
        },
    }


def _require_own_files(
    environments: dict[str, CopyEnvironment],
    wrong: dict[str, dict[str, str]],
    before: dict[str, _Answer],
    answers: dict[str, _Answer],
) -> None:
    """Stop unless the source folders corrected what was wrong before, and nothing else moved."""
    still_wrong = _misplaced(environments, answers)
    for version, environment in environments.items():
        for name, now in answers[version].found.items():
            earlier = before[version].found[name]
            if name in still_wrong[version]:
                right = environment.modules[name][0]
            elif earlier and earlier != now and name not in wrong[version]:
                # The new search path hides it, for example a module of Python.
                right = earlier[0]
            else:
                continue
            there = answers[version].shown(now[0]) if now else "nowhere"
            raise CheckError(
                f"The {version} version would not load the right files: {name} loads from {there} "
                f"and not from {right}. {ADVICE}"
            )


def _misplaced(
    environments: dict[str, CopyEnvironment], answers: dict[str, _Answer]
) -> dict[str, dict[str, str]]:
    wrong = {version: environments[version].misplaced(answers[version]) for version in answers}
    # The installation fits the current files. If the edit moved a package, it leads to nothing in
    # the old version. What the new version finds without an installation says nothing.
    for name in environments["old"].modules:
        found = answers["new"].found[name]
        if (
            found
            and answers["old"].found[name] is None
            and answers["new"].is_own(found[0])
            and Path(found[0]).parents[name.count(".")] != answers["new"].first
        ):
            wrong["old"][name] = "nowhere"
    return wrong


def _doubt(environments: dict[str, CopyEnvironment], answers: dict[str, _Answer]) -> str | None:
    """Why the answers do not show that each version runs its own files only."""
    named = {name for environment in environments.values() for name in environment.others}
    for name in sorted(named):
        if name.endswith(".py"):
            return f"{name} contains a full path into your project folder"
    for version, environment in environments.items():
        for name, found in answers[version].found.items():
            if (
                found
                and name not in environment.modules
                and environment.is_elsewhere(answers[version], found)
            ):
                return f"the {version} version has no {name}, but Python finds it in {found[0]}"
    return None


class _PythonStart(NamedTuple):
    python: list[str]  # the words that start the same Python with the same options
    first: Path  # the folder that this Python puts first on its search path
    always: bool  # also with an option such as -P, which forbids the folder of a script


def _python_start(words: list[str], folder: Path, path: str) -> _PythonStart:
    """How a command starts Python. HEL must never start the agent to find out."""
    before: list[str] = []
    if words[0] == "env":
        count = next((n for n, word in enumerate(words[1:], 1) if "=" not in word), len(words))
        before, words = words[:count], words[count:]
    if words[1:2] == ["run"] and words[0] in PROJECT_RUNNERS:
        runner, count = words[0], 2
        while runner == "uv" and words[count:] and words[count] in UV_OPTIONS:
            count += UV_OPTIONS[words[count]]
        before, words = before + words[:count], words[count:]
        if runner == "uv" and words and words[0].endswith(".py"):
            if INLINE_PACKAGES.search(_first_bytes(folder / words[0])):
                raise _NotVerified("uv starts this script with packages of its own")
            words = ["python", *words]
    if words and not PYTHON.fullmatch(os.path.basename(words[0])):
        script = folder / words[0] if os.sep in words[0] else shutil.which(words[0], path=path)
        words = [*_interpreter(script), str(script)] if script else []
    if not words or not PYTHON.fullmatch(os.path.basename(words[0])):
        raise _NotVerified("the command in hel.yaml does not start Python directly")

    start, rest = [*before, words[0]], words[1:]
    while rest and rest[0].startswith("-") and rest[0] != "-":
        option = rest.pop(0)
        flags, kind, value = re.findall(r"(?s)^(--.*|-[^mcWX]*)([mcWX]?)(.*)", option)[0]
        if kind in ("m", "c"):
            return _PythonStart(start + ([flags] if flags != "-" else []), folder, False)
        start.append(option)
        if kind and not value and rest:
            start.append(rest.pop(0))
    if not rest or rest[0] == "-":
        return _PythonStart(start, folder, False)
    entry = folder / rest[0]
    if zipfile.is_zipfile(entry):
        raise _NotVerified("the agent is an archive with its own copy of the code")
    if entry.is_dir():
        return _PythonStart(start, entry, True)
    return _PythonStart(start, entry.resolve().parent, False)


def _interpreter(script: Path | str) -> list[str]:
    """What starts a script, by its first line."""
    first, _, rest = _first_bytes(script).decode("utf-8", "replace").partition("\n")
    if first == "#!/bin/sh" and rest.startswith("'''exec' "):
        # So pip writes a path that is too long for the first line or has a space in it.
        words = shlex.split(rest.partition("\n")[0])[1:]
        return [word for word in words if word not in ("$0", "$@")]
    words = first[2:].split() if first.startswith("#!") else []
    if words and os.path.basename(words[0]) == "env":
        words = [word for word in words[1:] if word != "-S"]
    return words


def _first_bytes(path: Path | str) -> bytes:
    with suppress(OSError), open(path, "rb") as file:
        return file.read(TEXT_START)
    return b""


def _import_place(file: Path, place: Path) -> tuple[Path, str]:
    """The folder from which Python imports a file, and its package, so that the file can import
    its neighbours as `from . import tools`."""
    folder, package = file.parent, ""
    while folder != place and (folder / "__init__.py").exists():
        package = f"{folder.name}.{package}".rstrip(".")
        folder = folder.parent
    return folder, package


def kill_group(group: int) -> None:
    # The group outlives its first process. macOS answers EPERM for a dead group.
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal.SIGKILL)


def _normal(name: str) -> str:
    """`Demo.Pkg` and `demo-pkg` are the same package."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _virtual_environment(copy: Path, folder: str) -> str | None:
    """The one closest to the settings file. A usual name comes first."""
    for parent in (PurePath(folder), *PurePath(folder).parents):
        names = [path.parent.name for path in (copy / parent).glob("*/pyvenv.cfg")]
        if names:
            order = {name: number for number, name in enumerate(ENVIRONMENT_NAMES)}
            return str(parent / min(names, key=lambda name: (order.get(name, len(order)), name)))
    return None


def _spellings(original: Path) -> list[str]:
    """Full paths that lead to the same folder: the real one and the one that the user typed."""
    found = [str(original)]
    typed = Path(os.environ.get("PWD", ""))
    for parent in (typed, *typed.parents):
        if parent.is_absolute() and parent.exists() and parent.samefile(original):
            found.append(str(parent))
    # On macOS /tmp and /var are links into /private.
    for short in [path.removeprefix("/private") for path in found]:
        if os.path.exists(short) and os.path.samefile(short, original):
            found.append(short)
    return found


def _pattern(written: tuple[bytes, ...], original: Path) -> re.Pattern[bytes]:
    """The original folder, but not `/backup/x/app`, `/x/app-old`, `/x/app2` or `/x/app.bak`."""
    # A space ends most paths, unless there is a folder such as `/x/app copy`.
    names = [path.name for path in original.parent.glob("* *")]
    longer = [name[len(original.name) :] for name in names if name.startswith(f"{original.name} ")]
    longest_first = sorted(written, key=len, reverse=True)
    return re.compile(
        rb"(?<![\w.~<}\x80-\xff-])(?:%b)(?![\w%%+~\x80-\xff-]|\.\w%b)"
        % (
            b"|".join(map(re.escape, longest_first)),
            b"".join(b"|" + re.escape(os.fsencode(end)) for end in longer),
        )
    )
