"""Two prepared copies of the user's project: the last commit and the current files (ADR-0022).

Everything is worked out on the copies, so an edit during a check cannot change the result.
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
    RESULTS_FOLDER,
    GitError,
    cache_folder,
    copy_project,
    delete_tree,
    git,
    remove,
    repair_links,
    same_file,
    share_file,
    start_repository,
)
from hel.check.entry import Place, files_named, find_entry, paths_of, with_entry
from hel.check.settings import SETTINGS_FILE, CheckError, Settings, load_old_settings

NAMES_SHOWN = 10
NO_OLD_VERSION = (
    "HEL needs an old version to compare your files with. There are two ways to go on. Commit the "
    "agent, edit it after that and run `hel check` again. Or compare two versions of one file: "
    "hel check --old-file PATH --new-file PATH"
)
ANOTHER_OLD_VERSION = (
    "Name another old version, for example hel check --old main or hel check --old HEAD~1, or "
    "compare two versions of one file: hel check --old-file PATH --new-file PATH"
)


@dataclass(frozen=True)
class Version:
    """One of the two agents that a check compares."""

    copy: Path
    folder: str  # where the agent starts, from the root of the project
    agent: str  # the command or the function


@dataclass(frozen=True)
class Versions:
    root: Path  # the user's project
    home: Path  # the private folder of this check
    old: Version
    new: Version
    source: dict[str, str | None]  # where the old version comes from
    source_text: str  # the same for the plan
    warnings: list[str]
    changed: list[str]
    untracked: list[str]
    left_out: list[str]


@contextmanager
def prepared_copies(folder: Path, settings: Settings, old: str | None) -> Iterator[Versions]:
    root = _repository(folder)
    if root is None:
        raise CheckError(f"{folder} is not in a git repository. {NO_OLD_VERSION}")
    revision = _find_revision(root, folder, old or "HEAD")
    home = Path(tempfile.mkdtemp(dir=cache_folder(root)))
    try:
        yield _prepare(root, folder, revision, home, settings)
    finally:
        try:
            delete_tree(home)
        except KeyboardInterrupt:
            delete_tree(home)
            raise
        if home.exists():
            print(f"Warning: some copies are still in {home}. Delete them.", file=sys.stderr)


def _prepare(
    root: Path, folder: Path, revision: _Revision, home: Path, settings: Settings
) -> Versions:
    copies = old, new = home / "old", home / "new"
    left_out = copy_project(root, new)
    shutil.copytree(new, old, symlinks=True)
    edit = _restore_commit(root, revision.commit, home, old, new, left_out)

    here = Place(new, git(folder, "rev-parse", "--show-prefix").rstrip("/\n"), root)
    there, old_settings = _old_settings(here._replace(copy=old), here, settings, edit)
    left_out |= _remove_task_files(copies, _task_files(settings, there, old_settings, here, edit))
    old_agent, warnings = _old_command(old_settings, settings, there, here, edit)
    test = _test_files(old_settings, there) | _test_files(asdict(settings), here)
    source_text = _revision_text(root, revision)
    if _is_same_agent((old_agent, there), (settings.agent, here), edit, test):
        names = sorted(edit.changed + edit.untracked)
        what = list_names("What changed does not belong to the agent", names)
        raise CheckError(
            "Nothing to compare: the current files are the same agent as the old version, "
            f"{source_text}. {what if names else 'No file changed'}. {ANOTHER_OLD_VERSION}"
        )
    # The commit may not have the folder of the settings file, and the agent starts there.
    (old / there.folder).mkdir(parents=True, exist_ok=True)
    for copy in copies:
        repair_links(copy, root)
        start_repository(copy)
    return Versions(
        root=root,
        home=home,
        old=Version(old, there.folder, old_agent),
        new=Version(new, here.folder, settings.agent),
        source=revision._asdict(),
        source_text=source_text,
        warnings=warnings,
        changed=edit.changed,
        untracked=edit.untracked,
        left_out=_summary(left_out),
    )


class _Edit(NamedTuple):
    """How the current files differ from the old version."""

    changed: list[str]
    untracked: list[str]
    renamed: dict[str, str]  # the old names of files that git recognises


def _old_settings(
    there: Place, here: Place, settings: Settings, edit: _Edit
) -> tuple[Place, dict[str, Any]]:
    """The settings of the old version and the folder where it starts. The edit can have moved
    them. Without any the old version starts where the new one does."""
    path = os.path.join(here.folder, SETTINGS_FILE)
    if (there.copy / path).exists():
        return there, load_old_settings(there.copy / path)
    entry = find_entry(settings.agent, here)
    moved = edit.renamed.get(path)
    for gone, values in _gone_settings(there, here, edit).items():
        place = there._replace(folder=os.path.dirname(gone))
        # Settings are short, so git often does not recognise them. The agent of the same file is
        # the same agent.
        start = find_entry(values.get("agent", ""), place)
        if start and entry and start.path in (entry.path, edit.renamed.get(entry.path)):
            moved = moved or gone
    if moved and os.path.basename(moved) == SETTINGS_FILE:
        place = there._replace(folder=os.path.dirname(moved))
        return place, load_old_settings(there.copy / moved)
    return there, {}


def _gone_settings(there: Place, here: Place, edit: _Edit) -> dict[str, dict[str, Any]]:
    """Every settings file that only the old version has, if HEL can read it."""
    found = {}
    for path in edit.changed:
        if os.path.basename(path) == SETTINGS_FILE and not (here.copy / path).exists():
            with suppress(CheckError):
                found[path] = load_old_settings(there.copy / path)
    return found


def _task_files(
    settings: Settings, there: Place, old_settings: dict[str, Any], here: Place, edit: _Edit
) -> set[str]:
    """Where the expected answers of both versions can lie, from the root of the project."""
    named = [(settings.tasks, here.folder), (old_settings.get("tasks", ""), there.folder)]
    for path, values in _gone_settings(there, here, edit).items():
        named.append((values.get("tasks", ""), os.path.dirname(path)))
    files = {
        path
        for name, folder in named
        for place in (there, here)
        for path in paths_of(name, place._replace(folder=folder))
        if name
    }
    return files | {edit.renamed[path] for path in files if path in edit.renamed}


def _remove_task_files(copies: tuple[Path, Path], files: set[str]) -> set[str]:
    """The agent must not find the expected answers of either version."""
    return {path for path in files for copy in copies if remove(copy, Path(path))}


def _old_command(
    old_settings: dict[str, Any], settings: Settings, there: Place, here: Place, edit: _Edit
) -> tuple[str, list[str]]:
    """How the old version starts, and what the user must know about it."""
    command, warnings = old_settings.get("agent", settings.agent), []
    if old_settings and "agent" not in old_settings:
        warnings.append(
            f"The {SETTINGS_FILE} of the old version has no `agent`, so the old version starts "
            "with the current command."
        )
    entry = find_entry(command, there._replace(copy=here.copy))
    if entry is None or find_entry(command, there):
        return command, warnings
    before = edit.renamed.get(entry.path)
    if before and (
        earlier := with_entry(command, entry, os.path.relpath(before, there.folder or "."))
    ):
        said = f"{entry.path} is {before} in the old version, which starts from there."
        return earlier, [*warnings, said]
    try:
        share_file(entry.path, here.copy, there.copy)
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


def _test_files(settings: dict[str, Any], place: Place) -> set[str]:
    """The settings, and the files that the scorer and the reset command name."""
    files = {os.path.join(place.folder, SETTINGS_FILE)}
    for command in filter(None, (settings.get("scorer"), settings.get("reset"))):
        files |= files_named(command, place)
    return files


def _is_same_agent(
    old: tuple[str, Place], new: tuple[str, Place], edit: _Edit, test: set[str]
) -> bool:
    """Whether nothing but the test differs. What the agent command names always belongs to the
    agent."""
    starts = [(shlex.split(command), place.folder) for command, place in (old, new)]
    agent = files_named(*old) | files_named(*new)
    return starts[0] == starts[1] and all(
        (path in test and path not in agent) or same_file(path, old[1].copy, new[1].copy)
        for path in edit.changed + edit.untracked
    )


class _Revision(NamedTuple):
    commit: str
    branch: str | None  # the name that the user gave, if it is one of a branch
    branch_commit: str | None  # where that branch is now


def _repository(folder: Path) -> Path | None:
    """The root of the user's repository. None when the folder is in no repository."""
    try:
        return Path(git(folder, "rev-parse", "--show-toplevel").rstrip("\n"))
    except GitError:
        if any((parent / ".git").exists() for parent in (folder, *folder.parents)):
            raise  # Git refuses a repository, for example because another user owns it.
        return None


def _find_revision(root: Path, folder: Path, name: str) -> _Revision:
    """The commit with this name. For a branch, the commit where the current work left it."""
    commit = _commit(root, name)
    if commit is None:
        if _commit(root, "HEAD") is None:
            raise CheckError(f"The current branch has no commit yet. {NO_OLD_VERSION}")
        raise CheckError(_unknown_name(root, folder, name))
    if name == "HEAD":
        return _Revision(commit, None, None)
    # Empty for a hash, for `HEAD~2` and for a name with more than one meaning.
    full_name = git(root, "rev-parse", "--symbolic-full-name", name).strip()
    if not full_name:
        places = [f"refs/{kind}/{name}" for kind in ("heads", "tags", "remotes")]
        same = git(root, "for-each-ref", "--format=%(refname)", *places).split()
        if len(same) > 1:
            raise CheckError(f"{name!r} is both {' and '.join(same)}. Write --old {same[0]}.")
    elif (folder / name).is_file() and name != full_name:
        raise CheckError(
            f"{name!r} is both {full_name} and a file. For the commit write --old {full_name}, "
            f"and for the file --old-file {name} --new-file PATH."
        )
    if not full_name.startswith(("refs/heads/", "refs/remotes/")):
        return _Revision(commit, None, None)
    try:
        return _Revision(git(root, "merge-base", commit, "HEAD").strip(), name, commit)
    except GitError:
        raise CheckError(
            f"{name} and your current commit have no common commit. "
            + (_shallow_clone(root) or "Name the commit to compare with: --old HASH.")
        ) from None


def _commit(root: Path, name: str) -> str | None:
    try:
        return git(root, "rev-parse", "--verify", f"{name}^{{commit}}").strip()
    except GitError:
        return None


def _unknown_name(root: Path, folder: Path, name: str) -> str:
    if (folder / name).is_file():
        return (
            f"{name!r} is a file, and --old takes a commit, a tag or a branch. To compare two "
            f"versions of one file: hel check --old-file {name} --new-file PATH"
        )
    remote = "--format=%(refname:lstrip=2)", f"refs/remotes/*/{name}"
    if found := git(root, "for-each-ref", *remote).split():
        advice = f"Did you mean --old {found[0]}?"
    else:
        advice = _shallow_clone(root) or "`git log --oneline` and `git branch --all` show names."
    return f"There is no commit, tag or branch {name!r} in this repository. {advice}"


def _shallow_clone(root: Path) -> str:
    """What to do when a commit can be missing only here."""
    if git(root, "rev-parse", "--is-shallow-repository").strip() != "true":
        return ""
    return (
        "This is a shallow clone, which lacks older commits. Fetch them with `git fetch "
        "--unshallow`, or in GitHub Actions with `fetch-depth: 0` for actions/checkout."
    )


def _revision_text(root: Path, revision: _Revision) -> str:
    commit, branch, branch_commit = revision
    subject = git(root, "-c", "log.showSignature=false", "show", "-s", "--format=%s", commit)
    text = f'{commit[:7]} "{subject.strip()}"'
    if branch and branch_commit:
        text += f", where your work left {branch} (now at {branch_commit[:7]})"
    return text


def _restore_commit(
    root: Path, commit: str, home: Path, old: Path, new: Path, left_out: set[str]
) -> _Edit:
    """Bring ``old`` back to the commit."""
    # Git reads the user's repository, but sees the copy as the working files, and reads and
    # writes a copy of the index.
    view = {
        "GIT_DIR": git(root, "rev-parse", "--absolute-git-dir").rstrip("\n"),
        "GIT_WORK_TREE": str(new),
        "GIT_INDEX_FILE": str(home / "index"),
    }
    index = root / git(root, "rev-parse", "--git-path", "index").rstrip("\n")
    if index.exists():
        shutil.copyfile(index, home / "index")
    _show_every_edit(new, view)
    _refuse_changed_submodules(root, commit, view)
    committed = _paths(git(root, "ls-tree", "-r", "--full-tree", "--name-only", "-z", commit))
    changed = _paths(git(new, "diff", "--name-only", "--no-renames", "-z", commit, variables=view))
    for path in changed:
        # The commit can hold a cache that the current files no longer have.
        folders = (*CACHES, RESULTS_FOLDER)
        left_out |= {str(parent) for parent in PurePath(path).parents if parent.name in folders}
    changed -= {path for path in changed if _is_under(path, left_out)}
    others = git(new, "ls-files", "--others", "--exclude-standard", "-z", variables=view)
    untracked = _paths(others) - committed
    # Installed packages belong to both versions, also when no ignore file names them. The
    # environment can also be a link.
    installed = {str(PurePath(path).parent) for path in untracked if path.endswith("/pyvenv.cfg")}
    installed |= {path for path in untracked if (new / path / "pyvenv.cfg").exists()}
    untracked -= {path for path in untracked if _is_under(path, installed)}

    renamed = _renamed_files(new, commit, untracked, view)

    for path in (changed | untracked) - committed:
        remove(old, Path(path))
    view |= {"GIT_WORK_TREE": str(old), "GIT_INDEX_FILE": str(home / "old-index")}
    git(old, "read-tree", commit, variables=view)
    restored = os.fsencode("\0".join(changed & committed))
    git(old, "checkout-index", "-f", "-z", "--stdin", stdin=restored, variables=view)
    return _Edit(sorted(changed), sorted(untracked), renamed)


def _renamed_files(
    new: Path, commit: str, untracked: set[str], view: dict[str, str]
) -> dict[str, str]:
    """The files that git recognises as renamed since the commit, each with its old name."""
    # Git compares an untracked file only when the index names it. It then reads the file itself,
    # so the empty content that the copied index gets here says nothing.
    empty = git(new, "hash-object", "--stdin", variables=view).strip()
    entries = os.fsencode("".join(f"100644 {empty}\t{path}\0" for path in untracked))
    git(new, "update-index", "-z", "--index-info", stdin=entries, variables=view)
    options = ("--name-status", "--find-renames", "--diff-filter=R", "-z")
    found = git(new, "diff", *options, commit, variables=view).split("\0")
    return dict(zip(found[2::3], found[1::3], strict=True))


def _refuse_changed_submodules(root: Path, commit: str, view: dict[str, str]) -> None:
    """The repository of the project does not have the old files of a submodule."""
    # In the user's folder, because without its own `.git` a submodule in a copy looks unchanged.
    options = ("--raw", "--no-renames", "--ignore-submodules=none", "-z")
    place = view | {"GIT_WORK_TREE": str(root)}
    found = git(root, "diff", *options, commit, variables=place).split("\0")
    changed = [
        path for modes, path in zip(found[::2], found[1::2], strict=False) if "160000" in modes[:14]
    ]
    if changed:
        what = list_names("Submodules that changed since the old version", changed)
        raise CheckError(
            f"HEL cannot bring back the old files of a submodule. {what}. Commit the change, in "
            "the submodule and in the project, and edit the agent after that. Or name an old "
            "version with the same submodule: hel check --old REVISION"
        )


def _show_every_edit(new: Path, view: dict[str, str]) -> None:
    """Clear the flags with which a user tells git not to report edits, in the copied index only."""
    listed = git(new, "ls-files", "-v", "-z", variables=view)
    flagged = [entry[2:] for entry in listed.split("\0") if entry and entry[0] not in "HM"]
    # A sparse checkout flags the files that it leaves out. They are not deleted.
    present = os.fsencode("\0".join(path for path in flagged if os.path.lexists(new / path)))
    # In one call git would use only one of the two.
    for flag in ("--no-assume-unchanged", "--no-skip-worktree") if present else ():
        git(new, "update-index", flag, "-z", "--stdin", stdin=present, variables=view)


def list_names(title: str, names: list[str]) -> str:
    shown = map(shown_name, names[:NAMES_SHOWN])
    more = f" and {len(names) - NAMES_SHOWN} more" if len(names) > NAMES_SHOWN else ""
    return f"{title} ({len(names)}): {', '.join(shown) or 'none'}{more}"


def shown_name(name: str) -> str:
    """An odd name must not break the output or pass for a line of it."""
    return name if name.isprintable() else repr(name)


def _paths(output: str) -> set[str]:
    return {path for path in output.split("\0") if path}


def _is_under(path: str, folders: set[str]) -> bool:
    return any(str(parent) in folders for parent in (PurePath(path), *PurePath(path).parents))


def _summary(left_out: set[str]) -> list[str]:
    """Caches lie in many folders, so each of their names appears once."""
    names = Counter(PurePath(path).name for path in left_out)
    repeated = {name for name in (".git", *CACHES) if names[name] > 1}
    single = [path for path in left_out if PurePath(path).name not in repeated]
    return sorted(single) + [f"{name} ({names[name]} folders)" for name in sorted(repeated)]
