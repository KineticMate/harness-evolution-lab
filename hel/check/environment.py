"""The environment of a copy: every command of a version uses the packages and the files of its own
working folder (ADR-0022).

A virtual environment, a link or an ``.env`` file can hold full paths into the user's folder.
Without a repair both versions would run the code that lies there. After the repair HEL asks the
project's Python where it loads the project from, and stops before the first run if that is not the
working folder.
"""

from __future__ import annotations

import ast
import copy
import errno
import json
import mmap
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import zipfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property
from importlib.metadata import Distribution, distributions
from pathlib import Path, PurePath
from typing import Any, NamedTuple
from urllib.parse import quote, unquote

from hel.check.copies import delete_tree, terminal_variables
from hel.check.disk import copy_file, copy_tree
from hel.check.entry import PYTHON, Place, python_option, split_runner
from hel.check.project_side import ANSWER_MARK
from hel.check.settings import SETTINGS_FILE, CheckError, function_of

ENVIRONMENT_NAMES = (".venv", "venv", "env")
# Often thousands of folders, and no files of the user.
INSTALLED = {".git", "node_modules", "site-packages"}
# Places inside a project that hold a copy of its source, and not the source.
BUILT = re.compile(
    r"(^|/)(site-packages|dist-packages|node_modules|build/(lib|bdist|__editable__)[^/]*)(/|$)"
)
INSTALLED_PLACE = re.compile(r"/(site|dist)-packages/")
TEXT_START = 8192  # a binary file has a zero byte near its start
# No more processes, open files or memory. That says nothing about the agent.
SYSTEM_LIMITS = (errno.EAGAIN, errno.EMFILE, errno.ENFILE, errno.ENOMEM)

PROJECT_SIDE = Path(__file__).with_name("project_side.py")
ANSWER_TIMEOUT_S = 60
ERROR_LINES = 10
INLINE_PACKAGES = re.compile(rb"^# /// script\s*$", re.MULTILINE)
# The files in which a project names the package that it installs.
PACKAGE_FILES = ("pyproject.toml", "setup.cfg", "setup.py")
PACKAGE_NAME = re.compile(r"""\bname\s*=\s*["']?([\w.-]+)""")
# Many packages install such a folder by mistake, and Python has a `test` too. No agent needs them.
NOT_NEEDED = {"benchmarks", "conftest", "docs", "examples", "scripts", "setup", "test", "tests"}

ADVICE = (
    "To avoid this, install the project in a virtual environment of its own: "
    "python3 -m venv .venv && .venv/bin/pip install -e ."
)
NOTE = (
    "They do so through PYTHONPATH. A Python that the agent starts without this variable or with "
    "the option -I loads the installed code, which is the same for both versions. `pip install "
    "-e .` in a virtual environment inside the project avoids this."
)
# The ways in which a file or a program can write a path: as it is, in a URL and in quotes.
WAYS: tuple[Callable[[str], str], ...] = (str, quote, lambda path: json.dumps(path)[1:-1])


class CopyEnvironment:
    """Working folders of one version, and what its command needs to start in one of them."""

    def __init__(self, user: str, command: str, start: Place, virtual: str | None) -> None:
        self.user = user  # whose command starts here, for messages
        self.command = command
        # The command starts in this folder, from the root of the project.
        self.copy, self.folder, self.original = start
        copy, original = self.copy, self.original
        self.virtual = virtual  # the folder of the virtual environment, from the root
        self._spellings = _spellings(original, copy / (self.virtual or "") / "bin")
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

    def for_script(self, user: str, command: str) -> CopyEnvironment:
        """The same files for the scorer or the reset command. It can start another Python than the
        agent, so it has source folders of its own."""
        script = copy.copy(self)
        script.user, script.command, script.source_folders = user, command, []
        return script

    def make_working_folder(
        self, place: Path, copy_function: Callable[[str, str], object] = copy_file
    ) -> None:
        copy_tree(self.copy, place, copy_function)
        repair = self.repair_to(place)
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

    def words(self, place: Path) -> list[str]:
        """The command as it must be in this working folder."""
        repair = self.repair_to(place)
        if function := function_of(self.command):
            file = Path(place, self.folder, repair(function[0])).resolve()
            folder, package = _import_place(file, place)
            python = self._python(place)
            return [python, str(PROJECT_SIDE), "call", str(folder), package, str(file), function[1]]
        return list(map(repair, shlex.split(self.command)))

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
        repair = self.repair_to(place)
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

    def python_start(self, place: Path) -> _PythonStart:
        if function_of(self.command):
            python, _, _, folder, *_ = self.words(place)
            return _PythonStart([python], Path(folder), True)
        search_path = self.variables(place)["PATH"]
        return _python_start(self.words(place), place / self.folder, search_path)

    def ask(self, place: Path, names: list[str], clean: Callable[[str], str]) -> _Answer:
        """Where the Python of the command loads these modules from, in one working folder."""
        start = self.python_start(place)
        question = [str(PROJECT_SIDE), "modules", str(start.first), str(start.always)]
        failure = f"The {self.user} does not start:"
        try:
            with subprocess.Popen(
                [*start.python, *question],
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
                    kill_group(process.pid, signal.SIGKILL)
        except subprocess.TimeoutExpired:
            raise CheckError(f"{failure} no answer within {ANSWER_TIMEOUT_S} s") from None
        except OSError as exc:
            if exc.errno in SYSTEM_LIMITS:
                raise
            raise CheckError(f"{failure} {exc}") from None
        _, mark, text = output.decode("utf-8", "replace").rpartition(ANSWER_MARK)
        if not mark:
            text = clean(self.as_original(errors.decode("utf-8", "replace"), place))
            raise CheckError(f"{failure} exit code {process.returncode}\n{last_lines(text)}")
        answer = _Answer(place=place, **ast.literal_eval(text))
        for path in (Path(answer.prefix), start.first):
            real = path.resolve()
            if any(p.exists() and p.samefile(self.original) for p in (real, *real.parents)):
                raise CheckError(
                    f"The {self.user} starts in your project folder and not in its own copy: "
                    f"{path}. Write a relative path in hel.yaml."
                )
        return answer

    @cached_property
    def modules(self) -> dict[str, list[str]]:
        """Every name under which Python could load a file of the project, with the places of that
        file. Any folder on the way to it can be the one on the search path."""
        modules: dict[str, list[str]] = {}
        for folder, names, files in os.walk(self.copy):
            place = PurePath(folder).relative_to(self.copy)
            if "pyvenv.cfg" in files:
                # The project itself can also be an environment.
                skipped = names if place.parts else ["bin", "include", "lib", "lib64"]
                names[:] = [name for name in names if name not in skipped]
            names[:] = [n for n in names if n != ".git" and not BUILT.search(str(place / n))]
            packages = [n for n in names if os.path.isfile(os.path.join(folder, n, "__init__.py"))]
            for name in (*packages, *(file for file in files if file.endswith(".py"))):
                # Not a link: what it leads to has a place of its own or is not in the project.
                if name != "__init__.py" and not os.path.islink(os.path.join(folder, name)):
                    parts = (*place.parts, name.removesuffix(".py"))
                    for start in range(len(parts)):
                        if all(part.isidentifier() for part in parts[start:]):
                            places = modules.setdefault(".".join(parts[start:]), [])
                            places.append(str(place / name))
        return modules

    def is_own(self, answer: _Answer, path: str) -> bool:
        """A source file in the working folder."""
        inside = _inside(path, answer.place)
        return inside is not None and not BUILT.search(inside)

    def strays(self, answer: _Answer, found: dict[str, list[str] | None]) -> dict[str, _Stray]:
        """What loads from elsewhere and can still belong to the project."""
        strays, others = {}, {}
        for name, places in sorted(found.items()):
            place = next((path for path in places or [] if not self.is_own(answer, path)), None)
            if place is None:
                continue
            others[name] = place
            package = others.get(name.rpartition(".")[0])
            if package and place.startswith(package + os.sep):
                continue  # It belongs to its package.
            homes = self._homes(answer, place)
            if homes is None:
                strays[name] = _Stray(place, None)
            elif homes:
                strays[name] = _Stray(place, self._right_places(name, place, homes))
        return strays

    def _homes(self, answer: _Answer, path: str) -> list[PurePath] | None:
        """The folders of the project that were installed to this place. Empty for Python and for
        another package that has only the same name, such as `tests`. None if nothing tells."""
        if not INSTALLED_PLACE.search(path):
            in_python = path.startswith(answer.library + os.sep)
            return [] if in_python else self._homes_of_source(answer, path)
        packages = answer.owners(path)
        if not packages:
            return None
        homes: list[PurePath] = []
        for package in packages:
            url = json.loads(package.read_text("direct_url.json") or "{}").get("url", "")
            source = unquote(url).removeprefix("file://")
            from_source = self._homes_of_source(answer, source) if source != unquote(url) else None
            named = self._package_folders.get(_name_of(package))
            homes += from_source or ([named] if named else [])
        return homes

    def _homes_of_source(self, answer: _Answer, path: str) -> list[PurePath] | None:
        """The same for a place among source files. The nearest package file says whose it is."""
        inside = _inside(path, answer.place) or _inside(path, self.original)
        if inside is not None:
            folders = (PurePath(inside), *PurePath(inside).parents)
            return [next((f for f in folders if _package_names(self.copy / f)), PurePath())]
        for folder in (Path(path), *Path(path).parents):
            if names := _package_names(folder):
                # In another checkout of the project a package lies in the same place.
                ends = [PurePath(*folder.parts[n:]) for n in range(1, len(folder.parts))]
                same = [end for end in ends if names & _package_names(self.copy / end)]
                known = [self._package_folders[n] for n in names if n in self._package_folders]
                return (same or known)[:1]
        return None

    @cached_property
    def _package_folders(self) -> dict[str, PurePath]:
        """The packages of the agent itself. The source of any other package can lie in the
        project only for reading."""
        folders = (PurePath(self.folder), *PurePath(self.folder).parents)
        return {name: f for f in reversed(folders) for name in _package_names(self.copy / f)}

    def _right_places(self, name: str, found: str, homes: list[PurePath]) -> list[str]:
        """Where this version has the module that an installation from these folders took."""
        same = _inside(found, self.original)
        if same and not BUILT.search(same) and (self.copy / same).exists():
            return [same]
        return [p for home in homes for p in self.source(name, home, self.modules.get(name, []))]

    def source(self, name: str, home: PurePath, places: list[str]) -> list[str]:
        """The one of these places from which a package in the folder ``home`` was built."""
        folders = {_search_folder(name, place): place for place in places}
        usual = {f: place for f, place in folders.items() if f in (home, home / "src")}
        # In `python/demo/demo.py` the file is a part of the package.
        outer = {f: p for f, p in folders.items() if not (self.copy / f / "__init__.py").exists()}
        folders = usual or outer or folders
        if len(folders) > 1:
            raise CheckError(
                f"HEL cannot tell from which folder the installed {name} comes: "
                f"{', '.join(sorted(folders.values()))}. Nothing was run. {ADVICE}"
            )
        return list(folders.values())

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

    def as_original(self, text: str, place: Path) -> str:
        """What a run printed, with the paths and the secrets that the user knows."""
        for write in WAYS:
            text = text.replace(write(str(place)), write(str(self.original)))
        return text

    def repair_to(self, place: Path) -> Callable[[str], str]:
        forms = self._forms(place)

        def repair(text: str) -> str:
            return os.fsdecode(self._pattern.sub(lambda match: forms[match[0]], os.fsencode(text)))

        return repair

    def _forms(self, target: Path) -> dict[bytes, bytes]:
        """Each way in which a file can write the original folder, with the same for ``target``."""
        forms: dict[bytes, bytes] = {}
        for write in WAYS:
            for spelling in self._spellings:
                forms.setdefault(os.fsencode(write(spelling)), os.fsencode(write(str(target))))
        return forms


class _NotVerified(Exception):
    """HEL has no way to ask where the code of the agent comes from. The message is the reason."""


class _Stray(NamedTuple):
    """A module that does not load from the working folder."""

    place: str
    # Where the version has it. Empty: nowhere. None: HEL cannot tell whose module it is.
    right: list[str] | None


@dataclass(frozen=True)
class _Answer:
    """What the Python of one version said in a working folder."""

    place: Path
    python: str
    version: str
    prefix: str
    library: str  # the modules of Python itself
    path: list[str]
    ignores_variables: bool
    found: dict[str, list[str] | None]  # the places of each module
    child: dict[str, list[str] | None]  # the same for a Python that the agent starts

    def shown(self, path: str) -> str:
        return path.removeprefix(f"{self.place}/")

    def owners(self, path: str) -> list[Distribution]:
        """The installed packages that brought this module, and not only a part of it."""
        for part in (PurePath(path), *PurePath(path).parents):
            top = os.path.join(part.parent, part.name.partition(".")[0])
            inside = PurePath(path).relative_to(part.parent)
            if found := [
                package
                for package, files in self._installed.get(top, [])
                if not files or f"\n{inside}/__init__." in files or f"\n{inside}," in files
            ]:
                return found
        return []

    @cached_property
    def _installed(self) -> dict[str, list[tuple[Distribution, str]]]:
        """Installed packages with the list of their files, by each name that they put on the
        search path. Packages of an operating system can lack the list."""
        installed: dict[str, list[tuple[Distribution, str]]] = {}
        for package in distributions(path=self.path):
            files = "\n" + (package.read_text("RECORD") or "")
            tops = set(re.findall(r"\n([^/,.\n]+)", files))
            if not files.strip():
                files = ""
                name = _name_of(package).replace("-", "_")
                tops = set((package.read_text("top_level.txt") or name).split())
            for top in tops:
                key = os.path.join(str(package.locate_file("")), top)
                installed.setdefault(key, []).append((package, files))
        return installed


def check_own_files(
    environments: dict[str, CopyEnvironment], home: Path, clean: Callable[[str], str]
) -> dict[str, Any]:
    """Make sure that the command of each environment loads its own files, before the first run
    costs anything."""
    places = {version: home / "runs" / version / "project" for version in environments}

    def ask() -> dict[str, _Answer]:
        return {
            version: environment.ask(places[version], names, clean)
            for version, environment in environments.items()
        }

    try:
        for environment in environments.values():
            environment.python_start(environment.copy)  # Before the time for the copies.
        for version, environment in environments.items():
            environment.make_working_folder(places[version])
        names = sorted({name for version in environments.values() for name in version.modules})
        answers = ask()
        wrong = _wrong(environments, answers, "child")
        for version, strays in _wrong(environments, answers, "found").items():
            wrong[version] |= strays
        if any(wrong.values()):
            for version, environment in environments.items():
                environment.source_folders = sorted(
                    {
                        str(_search_folder(name, place))
                        for name, stray in wrong[version].items()
                        for place in stray.right or []
                    }
                )
            before, answers = answers, ask()
            _require_own_files(environments, wrong, before, answers)
        # The answer needs the working folders, because it reads what is installed there.
        doubt = _doubt(environments, answers)
    except _NotVerified as exc:
        return {"verified": False, "reason": str(exc), "note": None}
    finally:
        for place in places.values():
            delete_tree(place.parent)
    return {
        "verified": doubt is None,
        "reason": doubt,
        "note": NOTE if any(wrong.values()) else None,
        **{
            version: {
                "python": answer.shown(answer.python),
                "version": answer.version,
                "pythonpath": environments[version].source_folders,
            }
            for version, answer in answers.items()
        },
    }


def _wrong(
    environments: dict[str, CopyEnvironment], answers: dict[str, _Answer], view: str
) -> dict[str, dict[str, _Stray]]:
    """The modules that each version has and loads from elsewhere."""
    wrong = {}
    for version, answer in answers.items():
        strays = environments[version].strays(answer, getattr(answer, view))
        wrong[version] = {name: stray for name, stray in strays.items() if stray.right}
    if "old" not in environments:
        return wrong
    # The installation fits the current files. If the edit moved a package, it leads to nothing in
    # the old version. What the new version finds without an installation says nothing.
    old, new = environments["old"], environments["new"]
    for name, places in old.modules.items():
        if answers["new"].child[name] and not getattr(answers["old"], view)[name]:
            moved = [
                place
                for place in places
                if place not in new.modules.get(name, [])
                and not (old.copy / _search_folder(name, place) / "__init__.py").exists()
            ]
            if moved:
                wrong["old"][name] = _Stray("nowhere", old.source(name, PurePath(), moved))
    return wrong


def _require_own_files(
    environments: dict[str, CopyEnvironment],
    wrong: dict[str, dict[str, _Stray]],
    before: dict[str, _Answer],
    answers: dict[str, _Answer],
) -> None:
    """Stop unless the source folders corrected what was wrong before, and nothing else moved."""
    still_wrong = _wrong(environments, answers, "found")
    for version, answer in answers.items():
        user = environments[version].user
        for name, stray in still_wrong[version].items():
            right = folder_names(stray.right or [])
            options = "Your command starts Python with -I or -E, so HEL cannot correct this. "
            raise CheckError(
                f"The {user} would not load the right files: {name} loads from "
                f"{answer.shown(stray.place)} and not from {right}. Nothing was run. "
                f"{options if answer.ignores_variables else ''}{ADVICE}"
            )
        corrected = tuple(stray.place for stray in wrong[version].values())
        for name, now in answer.found.items():
            earlier = before[version].found[name]
            if (
                earlier
                and earlier != now
                and not f"{earlier[0]}/".startswith(tuple(f"{place}/" for place in corrected))
                and name.partition(".")[0] not in NOT_NEEDED
            ):
                in_python = earlier[0].startswith(answer.library + os.sep)
                there = f"Python's own {name}" if in_python else answer.shown(earlier[0])
                raise CheckError(
                    f"The {user} would not load the right files. To load its own files "
                    f"it needs {folder_names(environments[version].source_folders)} first on the "
                    f"search path of Python, and there {answer.shown((now or ['nothing'])[0])} "
                    f"would replace {there}. Nothing was run. {ADVICE}"
                )


def _doubt(environments: dict[str, CopyEnvironment], answers: dict[str, _Answer]) -> str | None:
    """Why the answers do not show that only its own files run in each environment."""
    named = {name for environment in environments.values() for name in environment.others}
    for name in sorted(named):
        if name.endswith(".py"):
            return f"{name} contains a full path into your project folder"
    for version, answer in answers.items():
        for path in filter(os.path.isabs, answer.path):
            if Path(path).resolve() in environments[version].original.parents:
                return f"Python also looks for modules in {path}, which holds your project folder"
        for view in (answer.found, answer.child):
            for name, stray in environments[version].strays(answer, view).items():
                place = answer.shown(stray.place)
                if stray.right is None:
                    return (
                        f"{name} loads from {place}, and HEL cannot tell whether that is a build "
                        "of your project"
                    )
                if not stray.right:
                    user = environments[version].user
                    return f"the {user} has no {name}, but Python finds it in {place}"
                if view is answer.child:
                    return f"a Python that it starts itself loads {name} from {place}"
    return None


def folder_names(folders: list[str]) -> str:
    return ", ".join("the project folder" if folder == "." else folder for folder in folders)


def _inside(path: str, folder: Path) -> str | None:
    """The path from this folder, also when a link leads there. None if it lies elsewhere."""
    for way in (path, os.path.realpath(path)):
        if way == str(folder) or way.startswith(f"{folder}/"):
            return os.path.relpath(way, folder)
    return None


def _search_folder(name: str, place: str) -> PurePath:
    """The folder that must be on the search path to load this module from there."""
    return PurePath(*PurePath(place).parts[: -1 - name.count(".")])


def _package_names(folder: Path) -> set[str]:
    """The name under which a folder can be installed."""
    names: set[str] = set()
    for file in PACKAGE_FILES:
        with suppress(OSError):
            text = (folder / file).read_text(encoding="utf-8", errors="replace")
            # Only the first one: later names are those of authors or of package indexes.
            names.update(map(_normal, PACKAGE_NAME.findall(text)[:1]))
    return names


def _name_of(package: Distribution) -> str:
    text = package.read_text("METADATA") or package.read_text("PKG-INFO") or ""
    name = re.search(r"^Name: *(\S+)", text, re.MULTILINE)
    return _normal(name[1]) if name else ""


class _PythonStart(NamedTuple):
    python: list[str]  # the words that start the same Python with the same options
    first: Path  # the folder that this Python puts first on its search path
    always: bool  # also with an option such as -P, which forbids the folder of a script


def _python_start(words: list[str], folder: Path, path: str) -> _PythonStart:
    """How a command starts Python. HEL must never start the agent to find out."""
    before, words = split_runner(words)
    if "uv" in before and words and words[0].endswith(".py"):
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
        flags, kind, value = python_option(option)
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


def last_lines(text: str) -> str:
    """The end of what a program printed. Replace its secrets first: nobody would recognise the
    rest of a private key that was cut."""
    return "\n".join(text.splitlines()[-ERROR_LINES:])


def kill_group(group: int, number: int) -> bool:
    """Send a signal, or with 0 only ask. False when nothing is left of the group."""
    # The group outlives its first process. macOS answers EPERM for a dead group.
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def kill_session(session: int) -> None:
    """Kill what a script has put into another group, as with `timeout 60 python agent.py`. HEL
    starts each command in a new session, so this reaches no other process."""
    with suppress(OSError):
        for pid in _processes():
            with suppress(OSError):
                if os.getsid(pid) == session:
                    os.kill(pid, signal.SIGKILL)


def _processes() -> list[int]:
    """The numbers of all processes. Not from `ps`: small Linux images do not have it, and a macOS
    sandbox refuses to start it."""
    if sys.platform == "darwin":
        import ctypes  # Some builds of Python for Linux do not have it.

        found = (ctypes.c_int * 100_000)()  # macOS has no higher number
        count = ctypes.CDLL(None).proc_listallpids(found, ctypes.sizeof(found))
        return found[: max(count, 0)]
    return [int(name) for name in os.listdir("/proc") if name.isdigit()]


def _normal(name: str) -> str:
    """`Demo.Pkg` and `demo-pkg` are the same package."""
    return re.sub(r"[-_.]+", "-", name).lower()


def virtual_environment(start: Place) -> str | None:
    """The one closest to this folder. A usual name comes first."""
    copy, folder, _ = start
    for parent in (PurePath(folder), *PurePath(folder).parents):
        names = [path.parent.name for path in (copy / parent).glob("*/pyvenv.cfg")]
        if names:
            order = {name: number for number, name in enumerate(ENVIRONMENT_NAMES)}
            return str(parent / min(names, key=lambda name: (order.get(name, len(order)), name)))
        if (copy / parent / "pyvenv.cfg").exists():
            return str(parent)
    return None


def _spellings(original: Path, scripts: Path) -> list[str]:
    """Full paths that lead to the same folder: the real one, the one that the user typed, the one
    with which the virtual environment was made, and those that begin with the home folder."""
    used = {os.environ.get("PWD", ""), *(" ".join(_interpreter(s)[:1]) for s in scripts.glob("*"))}
    found = [str(original)]
    for path in sorted(used):
        for parent in (path, *map(str, PurePath(path).parents)):
            if os.path.isabs(parent) and _same_folder(parent, original):
                found.append(parent)
    # On macOS /tmp and /var are links into /private.
    for short in [path.removeprefix("/private") for path in found]:
        if _same_folder(short, original):
            found.append(short)
    home = os.path.realpath(os.path.expanduser("~"))
    if Path(home) in original.parents:
        inside = original.relative_to(home)
        found += [f"{name}/{inside}" for name in ("~", "$HOME", "${HOME}")]
    return list(dict.fromkeys(found))


def _same_folder(path: str, folder: Path) -> bool:
    return os.path.exists(path) and os.path.samefile(path, folder)


def _pattern(written: tuple[bytes, ...], original: Path) -> re.Pattern[bytes]:
    """The original folder, but not `/backup/x/app`, `/x/app-old`, `/x/app2` or `/x/app.bak`."""
    # A space ends most paths, unless there is a folder such as `/x/app copy`.
    names = [path.name for path in original.parent.glob("* *")]
    longer = [name[len(original.name) :] for name in names if name.startswith(f"{original.name} ")]
    longest_first = sorted(written, key=len, reverse=True)
    return re.compile(
        # `-I/x/app/include` is an option together with its value.
        rb"(?:(?<![\w.~<}\x80-\xff-])|(?<=[\s\"'=]-\w)|(?<=^-\w))"
        rb"(?:%b)(?![\w%%+~\x80-\xff-]|\.\w%b)"
        % (
            b"|".join(map(re.escape, longest_first)),
            b"".join(b"|" + re.escape(os.fsencode(end)) for end in longer),
        )
    )
