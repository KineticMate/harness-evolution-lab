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
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path, PurePath
from subprocess import PIPE
from typing import NamedTuple

from hel.check.disk import (
    WATCH_S,
    copy_file,
    folder_size,
    lock,
    require_space,
    room_for_copies,
)
from hel.check.settings import CheckError

RESULTS_FOLDER = ".hel"
NAMES_SHOWN = 10
MARK = ".made-by-hel"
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


def copy_project(root: Path, target: Path, worktrees: Path | None, full_copies: int) -> set[str]:
    """Copy the user's project, and return what was left out: other worktrees, whose links lie in
    this folder of git, and what no version of an agent needs. ``full_copies`` is how many copies
    of this size the disk must hold at least."""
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
                # Nor what the user cannot read, such as data of a container. The agent runs as the
                # same user.
                or not (
                    os.path.islink(path) or os.access(path, os.R_OK | (os.X_OK if is_folder else 0))
                )
            ):
                found.append(name)
                left_out.add(os.path.relpath(path, root))
        return found

    room_for_copies(target.parent, full_copies and folder_size(root, leave_out), full_copies)
    shutil.copytree(root, target, symlinks=True, ignore=leave_out, copy_function=copy_file)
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
    if source.is_symlink() and not follow_symlinks:
        shutil.copy2(source, place, follow_symlinks=False)
    else:
        copy_file(str(source), str(place))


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
                copy_file(target, str(path))


def start_repository(copy: Path) -> None:
    git(copy, "init", "-q", "-b", "main", "--template=")
    with (copy / ".git" / "config").open("a") as config:
        config.write(REPOSITORY_CONFIG)
    # Store the files as they are, without the filters of .gitattributes.
    (copy / ".git" / "info").mkdir(exist_ok=True)
    (copy / ".git" / "info" / "attributes").write_text(
        "* -text -filter -ident -working-tree-encoding\n"
    )
    git(copy, "add", "-A", writes_files=True)
    identity = ("-c", "user.name=hel", "-c", "user.email=hel@localhost")
    git(copy, *identity, "commit", "-q", "--allow-empty", "-m", "Project files")


@contextmanager
def private_folder(root: Path) -> Iterator[Path]:
    """A new folder for the copies of one check. The file next to it says that HEL made it, and has
    a lock that the system gives back when the process ends in any way. Without the lock the folder
    belongs to a check that was killed."""
    cache = cache_folder(root)
    left = [
        (mark, held) for mark in cache.glob(f"check-*{MARK}") if (held := lock(mark)) is not None
    ]
    home = Path(tempfile.mkdtemp(prefix="check-", dir=cache))
    # Another check must never see the mark without its lock, so it gets its place after that.
    new_mark = home / "mark"
    new_mark.touch()
    own_held = lock(new_mark)
    own = new_mark.rename(home.with_suffix(MARK))
    try:
        for mark, held in left:
            _delete_copies(mark)
            os.close(held)
        yield home
    finally:
        _delete_copies(own)
        if own_held is not None:
            os.close(own_held)


def _delete_copies(mark: Path) -> None:
    home = mark.with_suffix("")
    try:
        delete_tree(home)
    except KeyboardInterrupt:
        delete_tree(home)
        raise
    if home.exists():
        print(f"Warning: some copies are still in {home}. Delete them.", file=sys.stderr)
    else:
        mark.unlink(missing_ok=True)  # Last, so that the next check can finish the work.


def cache_folder(root: Path) -> Path:
    place = os.environ.get("XDG_CACHE_HOME", "")
    # Agents can skip files whose full path has a hidden part, and macOS has a place without one.
    usual = "Library/Caches" if sys.platform == "darwin" else ".cache"
    base = Path(place) if os.path.isabs(place) else Path.home() / usual
    folder = base.resolve() / "hel" / "check"
    if folder.is_relative_to(root):
        raise CheckError(
            f"The copies of a check must lie outside the project, and {folder} is inside it. "
            "Set XDG_CACHE_HOME to a folder outside."
        )
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def git(
    cwd: Path,
    *args: str,
    stdin: bytes = b"",
    variables: dict[str, str] | None = None,
    writes_files: bool = False,
) -> str:
    """Run git in the user's repository or in a copy. ``writes_files`` is only for a copy: git can
    then fill the disk, so HEL watches it."""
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
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=PIPE, stdout=PIPE, stderr=PIPE)
    except FileNotFoundError:
        raise CheckError("git is not installed, and hel check needs it.") from None
    with process:
        try:
            output, errors = _wait(process, stdin, cwd if writes_files else None)
        except BaseException:
            process.kill()
            raise
    if process.returncode:
        raise GitError(f"git: {errors.decode('utf-8', 'replace').strip()}")
    return os.fsdecode(output)


def _wait(
    process: subprocess.Popen[bytes], stdin: bytes, watched: Path | None
) -> tuple[bytes, bytes]:
    if watched is None:
        return process.communicate(stdin)
    sent: bytes | None = stdin
    while True:
        try:
            return process.communicate(sent, WATCH_S)
        except subprocess.TimeoutExpired:
            sent = None  # It goes on with what it got the first time.
            require_space(watched)


def list_names(title: str, names: list[str]) -> str:
    shown = map(shown_name, names[:NAMES_SHOWN])
    more = f" and {len(names) - NAMES_SHOWN} more" if len(names) > NAMES_SHOWN else ""
    return f"{title} ({len(names)}): {', '.join(shown) or 'none'}{more}"


def shortened(text: str, length: int) -> str:
    """The start of a long JSON value, with a mark and the closing quote of a text."""
    end = '..."' if text.startswith('"') else "..."
    return text if len(text) <= length else text[: length - len(end)] + end


def shown_name(name: str) -> str:
    """An odd name must not break the output or pass for a line of it."""
    return name if name.isprintable() else repr(name)
