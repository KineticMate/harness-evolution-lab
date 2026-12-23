"""Two prepared copies of the user's project: the old version and the current files (ADR-0022).

Everything is worked out on the copies, so an edit during a check cannot change the result. The old
version is a commit, or the current files with one file in an older version.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path, PurePath
from typing import Any, NamedTuple

from hel.check.copies import (
    CACHES,
    Edit,
    cache_folder,
    copy_project,
    delete_tree,
    list_names,
    remove,
    repair_links,
    same_file,
    share_file,
    start_repository,
)
from hel.check.entry import Place, files_named, find_entry, paths_of, with_entry
from hel.check.revisions import (
    NO_OLD_VERSION,
    Project,
    Revision,
    find_project,
    find_revision,
    restore_commit,
)
from hel.check.settings import SETTINGS_FILE, CheckError, Settings, load_old_settings

ANOTHER_OLD_VERSION = (
    "Name another old version, for example hel check --old main or hel check --old HEAD~1, or "
    "compare two versions of one file: hel check --old-file PATH --new-file PATH"
)


class Request(NamedTuple):
    """What the user wants to compare the current files with. By default, the last commit."""

    old: str | None  # a commit, a tag or a branch
    old_file: str | None  # or two versions of one file
    new_file: str | None

    def options(self) -> list[str]:
        named = [("--old", self.old), ("--old-file", self.old_file), ("--new-file", self.new_file)]
        return [word for name, value in named if value is not None for word in (name, value)]


class TwoFiles(NamedTuple):
    file: str  # the old one, as the user named it
    old_path: str | None  # the same from the root of the project, if it lies inside
    content: bytes  # of the old one
    new_path: str

    @property
    def text(self) -> str:
        return f"the current files with {self.file} in place of {self.new_path}"


@dataclass(frozen=True)
class Version:
    """One of the two agents that a check compares."""

    place: Place  # where it starts, in its prepared copy
    agent: str  # the command or the function


@dataclass(frozen=True)
class Versions:
    home: Path  # the private folder of this check
    old: Version
    new: Version
    source: Revision | TwoFiles  # where the old version comes from
    warnings: list[str]
    changed: list[str]
    untracked: list[str]
    others: list[str]  # for the plan: what it must say about all other files
    left_out: list[str]


@contextmanager
def prepared_copies(folder: Path, settings: Settings, request: Request) -> Iterator[Versions]:
    project = find_project(folder)
    source: Revision | TwoFiles
    if request.old_file is not None or request.new_file is not None:
        # Without git the project is the folder of the settings file.
        project = project or Project(folder.resolve(), "", None)
        source = _read_two_files(project.root, folder, request)
    elif project is None:
        raise CheckError(f"{folder} is not in a git repository. {NO_OLD_VERSION}")
    else:
        source = find_revision(project.root, folder, "HEAD" if request.old is None else request.old)
    home = Path(tempfile.mkdtemp(dir=cache_folder(project.root)))
    try:
        yield _prepare(project, source, home, settings)
    finally:
        try:
            delete_tree(home)
        except KeyboardInterrupt:
            delete_tree(home)
            raise
        if home.exists():
            print(f"Warning: some copies are still in {home}. Delete them.", file=sys.stderr)


def _prepare(
    project: Project, source: Revision | TwoFiles, home: Path, settings: Settings
) -> Versions:
    old, new = (Place(home / name, project.folder, project.root) for name in ("old", "new"))
    left_out = copy_project(project.root, new.copy, project.worktrees)
    shutil.copytree(new.copy, old.copy, symlinks=True)
    if isinstance(source, Revision):
        edit = restore_commit(project.root, source.commit, home, old.copy, new.copy, left_out)
    else:
        edit = _put_old_file(source, old.copy)

    gone = _gone_settings(old, new, edit)
    old, old_settings = _old_settings(old, new, settings, edit, gone)
    # The agent must not find the expected answers of either version.
    for path in _task_files((new, asdict(settings)), (old, old_settings), *gone, edit=edit):
        if [copy for copy in (old.copy, new.copy) if remove(copy, Path(path))]:
            left_out.add(path)
    old_agent, warnings = _old_command(old, new, settings, old_settings, edit)
    versions = Versions(
        home=home,
        old=Version(old, old_agent),
        new=Version(new, settings.agent),
        source=source,
        warnings=warnings,
        changed=edit.changed,
        untracked=edit.untracked,
        others=_other_files(source, new.copy, edit),
        left_out=_summary(left_out),
    )
    _require_two_agents(
        versions, _test_files(old, old_settings) | _test_files(new, asdict(settings))
    )
    # The commit may not have the folder of the settings file, and the agent starts there.
    (old.copy / old.folder).mkdir(parents=True, exist_ok=True)
    for copy in (old.copy, new.copy):
        repair_links(copy, project.root)
        start_repository(copy)
    return versions


def _read_two_files(root: Path, folder: Path, request: Request) -> TwoFiles:
    if request.old is not None:
        raise CheckError(
            "Use either --old or --old-file with --new-file. The first names a whole old version, "
            "and the second an old version of one file."
        )
    old, new = request.old_file, request.new_file
    if old is None or new is None:
        raise CheckError(
            "--old-file and --new-file belong together: hel check --old-file PATH --new-file PATH"
        )
    try:
        content = (folder / old).read_bytes()
    except OSError as exc:
        raise CheckError(f"HEL cannot read {old}: {exc.strerror}") from None
    if not (folder / new).is_file():
        raise CheckError(f"There is no file {new}. --new-file names the current version.")
    # A link can lead to the file.
    old_path, new_path = (Path(os.path.realpath(folder / name)) for name in (old, new))
    if not new_path.is_relative_to(root):
        raise CheckError(
            f"{new_path} lies outside the project folder {root}. The agent runs in a copy of the "
            "project, so --new-file must be one of its files."
        )
    if content == new_path.read_bytes():
        raise CheckError(f"Nothing to compare: both files hold the same, {old} and {new}.")
    inside = str(old_path.relative_to(root)) if old_path.is_relative_to(root) else None
    return TwoFiles(old, inside, content, str(new_path.relative_to(root)))


def _put_old_file(files: TwoFiles, old: Path) -> Edit:
    """Give the old version the content of the old file, at the path of the new one."""
    place = old / files.new_path
    if not place.is_file():
        raise CheckError(
            f"HEL leaves {files.new_path} out of both copies, so the agent would find no version "
            "of it. Name another file."
        )
    mode = place.stat().st_mode
    place.unlink()  # It can forbid changes.
    place.write_bytes(files.content)
    place.chmod(mode)
    return Edit([files.new_path], [], {})


def _other_files(source: Revision | TwoFiles, new: Path, edit: Edit) -> list[str]:
    if isinstance(source, Revision):
        return [list_names("Untracked files", edit.untracked)]
    said = ["All other files are the same in both versions, with your uncommitted edits."]
    if source.old_path:
        stays = (new / source.old_path).is_file()
        where = "also stays where it is, in both copies" if stays else "itself is in neither copy"
        said.append(f"{source.old_path} {where}.")
    return said


_PlacedSettings = tuple[Place, dict[str, Any]]


def _gone_settings(old: Place, new: Place, edit: Edit) -> list[_PlacedSettings]:
    """Every settings file that only the old version has, if HEL can read it."""
    found = []
    for path in edit.changed:
        if os.path.basename(path) == SETTINGS_FILE and not (new.copy / path).exists():
            with suppress(CheckError):
                place = old._replace(folder=os.path.dirname(path))
                found.append((place, load_old_settings(old.copy / path)))
    return found


def _old_settings(
    old: Place, new: Place, settings: Settings, edit: Edit, gone: list[_PlacedSettings]
) -> _PlacedSettings:
    """The settings of the old version and where it starts. The edit can have moved both. Without
    old settings the old version starts where the new one does."""
    path = os.path.join(new.folder, SETTINGS_FILE)
    if (old.copy / path).exists():
        return old, load_old_settings(old.copy / path)
    before = edit.renamed.get(path, "")
    if os.path.basename(before) == SETTINGS_FILE:
        place = old._replace(folder=os.path.dirname(before))
        return place, load_old_settings(old.copy / before)
    # Settings are short, so git often does not recognise them. Those that start the same file
    # belong to the same agent.
    entry = find_entry(settings.agent, new)
    for place, values in gone:
        start = find_entry(values.get("agent", ""), place)
        if start and entry and start.path in (entry.path, edit.renamed.get(entry.path)):
            return place, values
    return old, {}


def _task_files(*settings: _PlacedSettings, edit: Edit) -> set[str]:
    """Where the expected answers can lie, from the root of the project."""
    files = {
        path
        for place, values in settings
        if values.get("tasks")
        for name in ("old", "new")  # A link can lead elsewhere in the other version.
        for path in paths_of(values["tasks"], place._replace(copy=place.copy.with_name(name)))
    }
    return files | {edit.renamed[path] for path in files if path in edit.renamed}


def _old_command(
    old: Place, new: Place, settings: Settings, old_settings: dict[str, Any], edit: Edit
) -> tuple[str, list[str]]:
    """How the old version starts, and what the user must know about it."""
    command, warnings = old_settings.get("agent", settings.agent), []
    if old_settings and "agent" not in old_settings:
        warnings.append(
            f"The {SETTINGS_FILE} of the old version has no `agent`, so the old version starts "
            "with the current command."
        )
    entry = find_entry(command, old._replace(copy=new.copy))
    if entry is None or find_entry(command, old):
        return command, warnings
    before = edit.renamed.get(entry.path)
    if before and (
        earlier := with_entry(command, entry, os.path.relpath(before, old.folder or "."))
    ):
        said = f"{entry.path} is {before} in the old version, which starts from there."
        return earlier, [*warnings, said]
    try:
        share_file(entry.path, new.copy, old.copy)
    except OSError as exc:
        raise CheckError(
            f"The old version has no {entry.path}, and HEL cannot copy the current one into it: "
            f"{exc}. {ANOTHER_OLD_VERSION}"
        ) from None
    said = (
        f"The old version has no {entry.path}, so HEL copies the current one into it. Both "
        "versions share this file, and changes in it are not measured."
    )
    return command, [*warnings, said]


def _test_files(place: Place, settings: dict[str, Any]) -> set[str]:
    """The settings, and the files that the scorer and the reset command name."""
    files = set(paths_of(SETTINGS_FILE, place))
    for command in filter(None, (settings.get("scorer"), settings.get("reset"))):
        files |= files_named(command, place)
    return files


def _require_two_agents(versions: Versions, test: set[str]) -> None:
    """Nobody should pay to compare an agent with itself. What the agent command names always
    belongs to the agent, also when it is a part of the test."""
    old, new = versions.old, versions.new
    test = test - files_named(old.agent, old.place) - files_named(new.agent, new.place)
    names = sorted(versions.changed + versions.untracked)
    if (
        shlex.split(old.agent) == shlex.split(new.agent)
        and old.place.folder == new.place.folder
        and all(name in test or same_file(name, old.place.copy, new.place.copy) for name in names)
    ):
        what = list_names("What changed does not belong to the agent", names)
        advice = ANOTHER_OLD_VERSION
        if isinstance(versions.source, TwoFiles):
            advice = "Name two versions of a file that the agent uses."
        raise CheckError(
            "Nothing to compare: the current files are the same agent as the old version, "
            f"{versions.source.text}. {what if names else 'No file changed'}. "
            f"{advice}"
        )


def _summary(left_out: set[str]) -> list[str]:
    """Caches lie in many folders, so each of their names appears once."""
    names = Counter(PurePath(path).name for path in left_out)
    repeated = {name for name in (".git", *CACHES) if names[name] > 1}
    single = [path for path in left_out if PurePath(path).name not in repeated]
    return sorted(single) + [f"{name} ({names[name]} folders)" for name in sorted(repeated)]
