"""Two prepared copies of the user's project: the old version and the current files (ADR-0022).

Everything is worked out on the copies, so an edit during a check cannot change the result. The old
version is a commit, or the current files with one file in an older version.
"""

from __future__ import annotations

import os
import shlex
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePath
from typing import Any, NamedTuple

from hel.check.copies import (
    CACHES,
    Edit,
    copy_project,
    list_names,
    private_folder,
    remove,
    repair_links,
    same_file,
    share_file,
    start_repository,
)
from hel.check.disk import (
    KEPT_FREE,
    copy_tree,
    folder_size,
    gb,
    room_for_copies,
    try_copy_on_write,
)
from hel.check.entry import Entry, Place, files_named, find_entry, paths_of, with_entry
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
    "Name another old version. If the edit is already committed, that is the commit before it: "
    "hel check --old HEAD~1. For a branch, name the branch that it started from, for example "
    "hel check --old main. Or compare two versions of one file: hel check --old-file PATH "
    "--new-file PATH"
)

WORKING_FOLDERS = 2  # at least: before the first run HEL looks at one of each version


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
    copy_size: int = 0  # of an ordinary copy. With copy-on-write it takes almost no space.
    parallel: int = 1  # tasks at a time: the setting, or fewer if the disk has less room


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
    with private_folder(project.root) as home:
        yield _prepare(project, source, home, settings)


def _prepare(
    project: Project, source: Revision | TwoFiles, home: Path, settings: Settings
) -> Versions:
    old, new = (Place(home / name, project.folder, project.root) for name in ("old", "new"))
    settings_file = project.root / project.folder / SETTINGS_FILE
    from_project, shares_data = try_copy_on_write(settings_file, home)
    # Without copy-on-write a check needs two prepared copies and at least two working folders.
    full_copies = 0 if from_project else 1 if shares_data else 2 + WORKING_FOLDERS
    left_out = copy_project(project.root, new.copy, project.worktrees, full_copies)
    copy_tree(new.copy, old.copy)
    if isinstance(source, Revision):
        edit = restore_commit(project.root, source.commit, home, old.copy, new.copy, left_out)
    else:
        edit = _put_old_file(source, old.copy)

    gone = _gone_settings(old, new, edit)
    old, old_settings = _old_start(old, new, settings, edit, gone)
    # The agent must not find the expected answers of either version.
    old_test = {"tasks": settings.tasks} | old_settings
    for path in _task_files((new, asdict(settings)), (old, old_test), *gone, edit=edit):
        if [copy for copy in (old.copy, new.copy) if remove(copy, Path(path))]:
            left_out.add(path)
    if old.folder != new.folder:
        _move_ignored_files(old, new, edit)
    old_agent, shared, warnings = _old_command(old, new, settings, old_settings, edit)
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
    warnings += _require_two_agents(versions, [old_settings, asdict(settings)], shared)
    try:
        # The commit may not have the folder of the settings file, and the agent starts there.
        (old.copy / old.folder).mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError):
        raise CheckError(
            f"The old version cannot start in {old.folder}, because it has a file in its place. "
            f"{ANOTHER_OLD_VERSION}"
        ) from None
    for copy in (old.copy, new.copy):
        repair_links(copy, project.root)
        start_repository(copy)
    size = 0 if shares_data else max(folder_size(old.copy), folder_size(new.copy))
    room = room_for_copies(home, size, WORKING_FOLDERS)
    parallel = min(settings.parallel, room // folders_per_run(settings))
    if parallel < settings.parallel:
        warnings.append(
            f"`parallel` is {parallel} in this check and not {settings.parallel}, because each "
            f"copy of the project takes {gb(size, up=True)} and {gb(KEPT_FREE)} must stay free."
        )
    return replace(versions, copy_size=size, parallel=parallel)


def folders_per_run(settings: Settings) -> int:
    """The scripts of a run have a folder of their own."""
    return 2 if settings.scorer or settings.reset else 1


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
    return Edit([files.new_path], [], {}, set(), set())


def _other_files(source: Revision | TwoFiles, new: Path, edit: Edit) -> list[str]:
    if isinstance(source, Revision):
        return [list_names("Untracked files, which the old version does not have", edit.untracked)]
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


def _old_start(
    old: Place, new: Place, settings: Settings, edit: Edit, gone: list[_PlacedSettings]
) -> _PlacedSettings:
    """Where the old version starts, and its settings if it has any. The edit can have moved the
    agent, its settings or both."""
    path = os.path.join(new.folder, SETTINGS_FILE)
    if (old.copy / path).exists():
        return old, load_old_settings(old.copy / path)

    def first_file(command: str, place: Place) -> str:
        """The entry file, or else the first file of the project that the command names."""
        named = (entry.path for entry in files_named(command, place))
        return next((name for name in named if name not in edit.ignored), "")

    entry = first_file(settings.agent, new)
    starts = [(first_file(found[1].get("agent", ""), found[0]), found) for found in gone]
    if entry and (stayed := dict(starts).get(entry)):
        return stayed
    if entry in edit.committed:
        return old, {}

    def files_from(place: Place) -> int:
        """How many files next to the agent come from this folder."""
        names = [name for name in edit.changed + edit.untracked if new.holds(name)]
        pairs = [(name, new.path_in(place, name)) for name in names if name != entry]
        return sum(
            edit.renamed.get(name) == before
            or (before in edit.committed and same_file(old.copy / before, new.copy / name))
            for name, before in pairs
        )

    def owner(before: str, files: list[tuple[str, _PlacedSettings]]) -> _PlacedSettings | None:
        """Agents in one repository can have equal files, and git then takes any of them for the
        old name. The agent with most of the other files is the right one."""
        before_edit = old.copy / before
        same = [found for file, found in files if file and same_file(old.copy / file, before_edit)]
        return max(same, key=lambda found: files_from(found[0]), default=None)

    if before := edit.renamed.get(entry):
        if known := owner(before, starts):
            return known
        # Without old settings. In a folder that stays, the entry file can have moved alone.
        inside = os.path.dirname(os.path.relpath(entry, new.folder or "."))
        place = old._replace(folder=os.path.dirname(before).removesuffix(inside).rstrip("/"))
        fits = os.path.dirname(new.path_in(place, entry)) == os.path.dirname(before)
        if fits and (not _has_folder(edit, new) or files_from(place)):
            return place, {}
        return old, {}
    before = edit.renamed.get(path, "")
    if os.path.basename(before) == SETTINGS_FILE:
        texts = [(os.path.join(found[0].folder, SETTINGS_FILE), found) for found in gone]
        place = old._replace(folder=os.path.dirname(before))
        return owner(before, texts) or (place, load_old_settings(old.copy / before))
    return old, {}


def _has_folder(edit: Edit, place: Place) -> bool:
    return any(map(place.holds, edit.committed))


def _move_ignored_files(old: Place, new: Place, edit: Edit) -> None:
    """Files such as `.env` moved with the agent, and git does not know where they were."""
    for path in filter(new.holds, edit.ignored):
        source, target = old.copy / path, new.path_in(old, path)
        if os.path.lexists(source) and not os.path.lexists(old.copy / target):
            # The old version can have a file or a link in place of the folder.
            with suppress(FileExistsError, NotADirectoryError):
                share_file(source, old.copy, target, follow_symlinks=False)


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
) -> tuple[str, list[str], list[str]]:
    """How the old version starts, the current files that it needs for that, and what the user
    must know about it."""
    command, shared, warnings = old_settings.get("agent", settings.agent), [], []
    if old_settings and "agent" not in old_settings:
        warnings.append(
            f"The {SETTINGS_FILE} of the old version has no `agent`, so the old version starts "
            "with the current command."
        )
    if old.folder != new.folder:
        warnings.append(
            f"The old version starts in {old.folder or 'the project folder'}, where HEL found the "
            "agent before the edit."
        )
    elif new.folder and not old_settings and not _has_folder(edit, new):
        warnings.append(
            f"The old version has no folder {new.folder}, where the agent starts. HEL creates it."
        )
    current = old._replace(copy=new.copy) if "agent" in old_settings else new
    present = {entry.word for entry in files_named(command, old)}
    for entry in files_named(command, current):
        if entry.word in present:
            continue
        before = edit.renamed.get(entry.path)
        if before and (
            earlier := with_entry(command, entry, os.path.relpath(before, old.folder or "."))
        ):
            command = earlier
            warnings.append(
                f"{entry.path} is {before} in the old version, so its command names that file."
            )
            continue
        try:
            share_file(new.copy / entry.path, old.copy, current.path_in(old, entry.path))
        except OSError as exc:
            raise CheckError(
                f"The old version has no {entry.path}, and HEL cannot copy the current one into "
                f"it: {exc}. {ANOTHER_OLD_VERSION}"
            ) from None
        shared.append(entry.path)
        warnings.append(
            f"The old version has no {entry.path}, so HEL copies the current one into it. Both "
            "versions share this file, and changes in it are not measured."
        )
    return command, shared, warnings


def _require_two_agents(
    versions: Versions, settings: list[dict[str, Any]], shared: list[str]
) -> list[str]:
    """Nobody should pay to compare an agent with itself. Return a warning when HEL cannot tell."""
    old, new = versions.old, versions.new
    if shlex.split(old.agent) != shlex.split(new.agent) or old.place.folder != new.place.folder:
        return []

    def paths(entries: Iterable[Entry], place: Place) -> set[str]:
        return {path for e in entries for path in paths_of(e.path, place._replace(folder=""))}

    agent, scripts, named = set(), set(), set()
    for version, values in zip((old, new), settings, strict=True):
        agent |= paths(files_named(version.agent, version.place), version.place)
        for command in filter(None, (values.get("scorer"), values.get("reset"))):
            named |= paths(files_named(command, version.place), version.place)
            if script := find_entry(command, version.place):
                scripts |= paths([script], version.place)
    settings_files = paths_of(SETTINGS_FILE, old.place) + paths_of(SETTINGS_FILE, new.place)
    # What the agent command names always belongs to the agent.
    test = scripts.union(settings_files) - agent
    names = sorted(versions.changed + versions.untracked)
    edited = [
        name
        for name in names
        if name not in test and not same_file(old.place.copy / name, new.place.copy / name)
    ]
    only_new = [name for name in edited if not os.path.lexists(old.place.copy / name)]
    if shared and only_new == edited:
        raise CheckError(
            f"There is no old agent to compare with: the old version, {versions.source.text}, has "
            f"no {shared[0]}, which the agent command names, and the edit changed none of its "
            f"files. {NO_OLD_VERSION}"
        )
    warnings = []
    if shared and only_new:
        what = list_names("The old version also lacks other new files", only_new)
        warnings.append(
            f"{what}. If they belong to an agent that is not in the old version, a verdict says "
            "nothing about your edit. Commit the agent then, and edit it after that."
        )
    if any(name in agent or name not in named for name in edited):
        return warnings
    if edited:
        what = list_names("The edit changed only files that `scorer` or `reset` names", edited)
        return [f"{what}. This check says something about the agent only if it reads them too."]
    what = list_names("What changed does not belong to the agent", names)
    if scripts.intersection(names):
        what += (
            ". HEL takes the scripts of `scorer` and `reset` for a part of the test. If the agent "
            "uses one of them too, move what both need to a file of its own"
        )
    advice = ANOTHER_OLD_VERSION
    if isinstance(versions.source, TwoFiles):
        advice = "Name two versions of a file that the agent uses."
    raise CheckError(
        "Nothing to compare: the current files are the same agent as the old version, "
        f"{versions.source.text}. {what if names else 'No file changed'}. {advice}"
    )


def _summary(left_out: set[str]) -> list[str]:
    """Caches lie in many folders, so each of their names appears once."""
    names = Counter(PurePath(path).name for path in left_out)
    repeated = {name for name in (".git", *CACHES) if names[name] > 1}
    single = [path for path in left_out if PurePath(path).name not in repeated]
    return sorted(single) + [f"{name} ({names[name]} folders)" for name in sorted(repeated)]
