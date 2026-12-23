"""The files of the copies that a check works with, and the calls of git (ADR-0022).

In the user's repository git only reads.
"""

from __future__ import annotations

import filecmp
import os
import shutil
import stat
import subprocess
import sys
from contextlib import suppress
from pathlib import Path, PurePath
from typing import NamedTuple

from hel.check.settings import CheckError

RESULTS_FOLDER = ".hel"
NAMES_SHOWN = 10
CACHES = ("__pycache__", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache")

# A git hook sets these. With them git, also inside the agent, would use the user's repository.
REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)

# In the repository of each copy: no hooks, no signing and no process in the background.
REPOSITORY_CONFIG = """
[core]
	hooksPath = /dev/null
	fsmonitor = false
[commit]
	gpgSign = false
[gc]
	auto = 0
[maintenance]
	auto = false
"""


class Edit(NamedTuple):
    """How the current files differ from the old version, with paths from the root."""

    changed: list[str]
    untracked: list[str]
    renamed: dict[str, str]  # the old names of the files that git recognises
    committed: set[str]  # every file of the old version in git
    ignored: set[str]  # and what both versions have although it is not in git


class GitError(CheckError):
    """A git command failed."""


def terminal_variables() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name not in REPOSITORY_VARIABLES}


def delete_tree(folder: Path) -> None:
    """Delete as much as possible. A run can leave files and folders that forbid changes."""
    if folder.is_symlink():
        # A run put a link in place of its folder. What lies behind it belongs to the user.
        folder.unlink()
        return
    try:
        shutil.rmtree(folder)
    except OSError:
        if not folder.exists():
            return
        with suppress(OSError):
            os.chmod(folder, 0o700)
            for parent, names, files in os.walk(folder):
                for path in (os.path.join(parent, name) for name in names + files):
                    _unlock(path)
                    if os.path.isdir(path) and not os.path.islink(path):
                        os.chmod(path, 0o700)
        shutil.rmtree(folder, ignore_errors=True)


def _unlock(path: str) -> None:
    """Remove the lock that Finder sets on a file or folder. On macOS shutil copies it."""
    if sys.platform == "darwin":
        if os.lstat(path).st_flags & (stat.UF_IMMUTABLE | stat.UF_APPEND):
            os.chflags(path, 0, follow_symlinks=False)


def copy_project(root: Path, target: Path, worktrees: Path | None) -> set[str]:
    """Copy the user's project, and return what was left out: other worktrees, whose links lie in
    this folder of git, and what no version of an agent needs."""
    left_out: set[str] = set()

    def leave_out(folder: str, names: list[str]) -> list[str]:
        found = []
        for name in names:
            path = os.path.join(folder, name)
            is_folder = os.path.isdir(path)
            if (
                name == ".git"
                or (is_folder and (name in CACHES or name == RESULTS_FOLDER))
                or (is_folder and worktrees and _is_worktree(path, worktrees))
                # A socket or a pipe cannot be copied.
                or not (is_folder or os.path.isfile(path) or os.path.islink(path))
            ):
                found.append(name)
                left_out.add(os.path.relpath(path, root))
        return found

    shutil.copytree(root, target, symlinks=True, ignore=leave_out)
    for folder, names, files in os.walk(target):
        for name in ("", *names, *files):
            _unlock(os.path.join(folder, name))
    return left_out


def _is_worktree(path: str, worktrees: Path) -> bool:
    """Ask the folder itself. The list of git has old paths, or the same path in other letters."""
    try:
        link = Path(path, ".git").read_text().removeprefix("gitdir: ").rstrip("\n")
        return Path(path, link).parent.samefile(worktrees)
    except (OSError, ValueError):
        return False


def remove(copy: Path, path: Path) -> bool:
    """Delete one file of a copy, if it is there, and the folders this empties."""
    target = copy / path
    # A folder on the way can be a link, and what lies behind it belongs to the user.
    if target.parent.resolve() != target.parent or not (target.is_file() or target.is_symlink()):
        return False
    target.unlink()
    for parent in path.parents[:-1]:
        if any((copy / parent).iterdir()):
            break
        (copy / parent).rmdir()
    return True


def share_file(source: Path, copy: Path, path: str, *, follow_symlinks: bool = True) -> None:
    """Give a copy one more file."""
    place = copy / path
    if place.parent.resolve() != place.parent:
        # What lies behind it belongs to the user.
        raise FileExistsError(f"{Path(path).parent} is a link")
    place.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, place, follow_symlinks=follow_symlinks)


def same_file(first: Path, second: Path) -> bool:
    """Whether two places hold the same, also when neither holds anything."""
    if first.is_symlink() or second.is_symlink():
        links = first.is_symlink() and second.is_symlink()
        return links and os.readlink(first) == os.readlink(second)
    if not (first.is_file() and second.is_file()):
        return first.is_file() == second.is_file()
    starts = os.access(first, os.X_OK) == os.access(second, os.X_OK)
    return starts and filecmp.cmp(first, second, shallow=False)


def repair_links(copy: Path, root: Path) -> None:
    for folder, names, files in os.walk(copy):
        for path in (Path(folder, name) for name in (*names, *files)):
            if not path.is_symlink():
                continue
            place = path.parent.relative_to(copy)
            target = os.path.normpath(place / os.readlink(path))
            if PurePath(target).parts[:1] == ("..",):
                # From a copy a link such as `../data` would lead into a folder of HEL.
                target = os.path.normpath(root / target)
                path.unlink()
                path.symlink_to(target)
            if (
                "site-packages" in place.parts
                and os.path.isfile(target)
                and not Path(target).resolve().is_relative_to(root)
            ):
                # uv can link installed files to its cache. All runs and projects would share them.
                path.unlink()
                shutil.copy2(target, path)


def start_repository(copy: Path) -> None:
    git(copy, "init", "-q", "-b", "main", "--template=")
    with (copy / ".git" / "config").open("a") as config:
        config.write(REPOSITORY_CONFIG)
    # Store the files as they are, without the filters of .gitattributes.
    (copy / ".git" / "info").mkdir(exist_ok=True)
    (copy / ".git" / "info" / "attributes").write_text(
        "* -text -filter -ident -working-tree-encoding\n"
    )
    git(copy, "add", "-A")
    identity = ("-c", "user.name=hel", "-c", "user.email=hel@localhost")
    git(copy, *identity, "commit", "-q", "--allow-empty", "-m", "Project files")


def cache_folder(root: Path) -> Path:
    place = os.environ.get("XDG_CACHE_HOME", "")
    base = Path(place) if os.path.isabs(place) else Path.home() / ".cache"
    folder = base.resolve() / "hel" / "check"
    if folder.is_relative_to(root):
        raise CheckError(
            f"The copies of a check must lie outside the project, and {folder} is inside it. "
            "Set XDG_CACHE_HOME to a folder outside."
        )
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def git(cwd: Path, *args: str, stdin: bytes = b"", variables: dict[str, str] | None = None) -> str:
    settings = (
        # No program of the user: no hook, no monitor and no signing.
        "core.hooksPath=/dev/null",
        "core.fsmonitor=false",
        "commit.gpgSign=false",
        # No file next to the user's index.
        "core.splitIndex=false",
        # No file listed as changed when only its times differ.
        "diff.autoRefreshIndex=true",
    )
    command = ["git", *(part for setting in settings for part in ("-c", setting)), *args]
    # In a partial clone git would fetch missing files. The second one forbids every connection.
    # GIT_NO_LAZY_FETCH does not do so in older versions of git.
    reads_only = {"GIT_OPTIONAL_LOCKS": "0", "GIT_ALLOW_PROTOCOL": ""}
    env = terminal_variables() | reads_only | (variables or {})
    try:
        result = subprocess.run(command, cwd=cwd, env=env, input=stdin, capture_output=True)
    except FileNotFoundError:
        raise CheckError("git is not installed, and hel check needs it.") from None
    if result.returncode:
        raise GitError(f"git: {result.stderr.decode('utf-8', 'replace').strip()}")
    return os.fsdecode(result.stdout)


def list_names(title: str, names: list[str]) -> str:
    shown = map(shown_name, names[:NAMES_SHOWN])
    more = f" and {len(names) - NAMES_SHOWN} more" if len(names) > NAMES_SHOWN else ""
    return f"{title} ({len(names)}): {', '.join(shown) or 'none'}{more}"


def shown_name(name: str) -> str:
    """An odd name must not break the output or pass for a line of it."""
    return name if name.isprintable() else repr(name)
