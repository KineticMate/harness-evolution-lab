"""Two prepared copies of the user's project: the last commit and the current files (ADR-0022).

Everything is worked out on the copies, so an edit during a check cannot change the result.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePath

from hel.check.copies import (
    CACHES,
    cache_folder,
    copy_project,
    delete_tree,
    git,
    remove,
    repair_links,
    start_repository,
)
from hel.check.settings import SETTINGS_FILE, CheckError, task_file_of


@dataclass(frozen=True)
class Versions:
    root: Path  # the user's project
    home: Path  # the private folder of this check
    old: Path
    new: Path
    folder: str  # where hel.yaml lies, from the root of the project
    commit: str
    subject: str
    changed: list[str]
    untracked: list[str]
    left_out: list[str]


@contextmanager
def prepared_copies(folder: Path, task_file: str) -> Iterator[Versions]:
    try:
        root = Path(git(folder, "rev-parse", "--show-toplevel").rstrip("\n"))
        commit = git(folder, "rev-parse", "--verify", "HEAD^{commit}").strip()
    except CheckError as exc:
        raise CheckError(
            "hel check compares your files with the last commit, so it needs a git repository "
            f"with a commit. Commit the agent first and edit it after that. ({exc})"
        ) from None
    home = Path(tempfile.mkdtemp(dir=cache_folder(root)))
    try:
        yield _prepare(root, folder, commit, home, task_file)
    finally:
        try:
            delete_tree(home)
        except KeyboardInterrupt:
            delete_tree(home)
            raise
        if home.exists():
            print(f"Warning: some copies are still in {home}. Delete them.", file=sys.stderr)


def _prepare(root: Path, folder: Path, commit: str, home: Path, task_file: str) -> Versions:
    old, new = home / "old", home / "new"
    left_out = copy_project(root, new)
    shutil.copytree(new, old, symlinks=True)
    changed, untracked = _restore_commit(root, commit, home, old, new, left_out)

    # The agent must not find the expected answers of either version.
    prefix = git(folder, "rev-parse", "--show-prefix").rstrip("\n")
    for name in {task_file, task_file_of(old / prefix / SETTINGS_FILE) or task_file}:
        for copy in (old, new):
            left_out |= _remove_task_file(copy, root, prefix, name)
    # The commit may not have the folder of the settings file, and the agent starts there.
    (old / prefix).mkdir(parents=True, exist_ok=True)
    for copy in (old, new):
        repair_links(copy, root)
        start_repository(copy)
    subject = git(root, "-c", "log.showSignature=false", "show", "-s", "--format=%s", commit)
    return Versions(
        root=root,
        home=home,
        old=old,
        new=new,
        folder=prefix,
        commit=commit,
        subject=subject.strip(),
        changed=changed,
        untracked=untracked,
        left_out=_summary(left_out),
    )


def _restore_commit(
    root: Path, commit: str, home: Path, old: Path, new: Path, left_out: set[str]
) -> tuple[list[str], list[str]]:
    """Bring ``old`` back to the commit. Return the changed and the untracked files of ``new``."""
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
    committed = _paths(git(root, "ls-tree", "-r", "--full-tree", "--name-only", "-z", commit))
    changed = _paths(git(new, "diff", "--name-only", "--no-renames", "-z", commit, variables=view))
    changed -= {path for path in changed if _is_under(path, left_out)}
    others = git(new, "ls-files", "--others", "--exclude-standard", "-z", variables=view)
    untracked = _paths(others) - committed
    # Installed packages belong to both versions, also when no ignore file names them. The
    # environment can also be a link.
    installed = {str(PurePath(path).parent) for path in untracked if path.endswith("/pyvenv.cfg")}
    installed |= {path for path in untracked if (new / path / "pyvenv.cfg").exists()}
    untracked -= {path for path in untracked if _is_under(path, installed)}

    for path in (changed | untracked) - committed:
        remove(old, Path(path))
    view |= {"GIT_WORK_TREE": str(old), "GIT_INDEX_FILE": str(home / "old-index")}
    git(old, "read-tree", commit, variables=view)
    restored = os.fsencode("\0".join(changed & committed))
    git(old, "checkout-index", "-f", "-z", "--stdin", stdin=restored, variables=view)
    return sorted(changed), sorted(untracked)


def _show_every_edit(new: Path, view: dict[str, str]) -> None:
    """Clear the flags with which a user tells git not to report edits, in the copied index only."""
    listed = git(new, "ls-files", "-v", "-z", variables=view)
    flagged = [entry[2:] for entry in listed.split("\0") if entry and entry[0] not in "HM"]
    # A sparse checkout flags the files that it leaves out. They are not deleted.
    present = os.fsencode("\0".join(path for path in flagged if os.path.lexists(new / path)))
    # In one call git would use only one of the two.
    for flag in ("--no-assume-unchanged", "--no-skip-worktree") if present else ():
        git(new, "update-index", flag, "-z", "--stdin", stdin=present, variables=view)


def _remove_task_file(copy: Path, root: Path, prefix: str, name: str) -> set[str]:
    if os.path.isabs(name):
        path = copy / os.path.relpath(os.path.realpath(name), root)
    else:
        path = copy / prefix / name
    # A link to a task file goes together with the file.
    targets = (path.parent.resolve() / path.name, path.resolve())
    inside = [target.relative_to(copy) for target in targets if target.is_relative_to(copy)]
    return {str(target) for target in inside if remove(copy, target)}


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
