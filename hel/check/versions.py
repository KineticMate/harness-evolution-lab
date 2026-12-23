"""Two prepared copies of the user's project: the last commit and the current files (ADR-0022).

Everything is worked out on the copies, so an edit during a check cannot change the result.
In the user's repository git only reads.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PurePath

from hel.check.settings import SETTINGS_FILE, CheckError, task_file_of

RESULTS_FOLDER = ".hel"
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


def terminal_variables() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name not in REPOSITORY_VARIABLES}


@contextmanager
def prepared_copies(folder: Path, task_file: str) -> Iterator[Versions]:
    try:
        root = Path(_git(folder, "rev-parse", "--show-toplevel").rstrip("\n"))
        commit = _git(folder, "rev-parse", "--verify", "HEAD^{commit}").strip()
    except CheckError as exc:
        raise CheckError(
            "hel check compares your files with the last commit, so it needs a git repository "
            f"with a commit. Commit the agent first and edit it after that. ({exc})"
        ) from None
    home = Path(tempfile.mkdtemp(dir=_cache_folder(root)))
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


def _prepare(root: Path, folder: Path, commit: str, home: Path, task_file: str) -> Versions:
    old, new = home / "old", home / "new"
    left_out = _copy_project(root, new)
    shutil.copytree(new, old, symlinks=True)
    changed, untracked = _restore_commit(root, commit, home, old, new, left_out)

    # The agent must not find the expected answers of either version.
    prefix = _git(folder, "rev-parse", "--show-prefix").rstrip("\n")
    for name in {task_file, task_file_of(old / prefix / SETTINGS_FILE) or task_file}:
        for copy in (old, new):
            left_out |= _remove_task_file(copy, root, prefix, name)
    # The commit may not have the folder of the settings file, and the agent starts there.
    (old / prefix).mkdir(parents=True, exist_ok=True)
    for copy in (old, new):
        _repair_links(copy, root)
        _start_repository(copy)
    subject = _git(root, "-c", "log.showSignature=false", "show", "-s", "--format=%s", commit)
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
        "GIT_DIR": _git(root, "rev-parse", "--absolute-git-dir").rstrip("\n"),
        "GIT_WORK_TREE": str(new),
        "GIT_INDEX_FILE": str(home / "index"),
    }
    index = root / _git(root, "rev-parse", "--git-path", "index").rstrip("\n")
    if index.exists():
        shutil.copyfile(index, home / "index")
    _show_every_edit(new, view)
    committed = _paths(_git(root, "ls-tree", "-r", "--full-tree", "--name-only", "-z", commit))
    changed = _paths(_git(new, "diff", "--name-only", "--no-renames", "-z", commit, variables=view))
    changed -= {path for path in changed if _is_under(path, left_out)}
    others = _git(new, "ls-files", "--others", "--exclude-standard", "-z", variables=view)
    untracked = _paths(others) - committed
    # Installed packages belong to both versions, also when no ignore file names them. The
    # environment can also be a link.
    installed = {str(PurePath(path).parent) for path in untracked if path.endswith("/pyvenv.cfg")}
    installed |= {path for path in untracked if (new / path / "pyvenv.cfg").exists()}
    untracked -= {path for path in untracked if _is_under(path, installed)}

    for path in (changed | untracked) - committed:
        _remove(old, Path(path))
    view |= {"GIT_WORK_TREE": str(old), "GIT_INDEX_FILE": str(home / "old-index")}
    _git(old, "read-tree", commit, variables=view)
    restored = os.fsencode("\0".join(changed & committed))
    _git(old, "checkout-index", "-f", "-z", "--stdin", stdin=restored, variables=view)
    return sorted(changed), sorted(untracked)


def _show_every_edit(new: Path, view: dict[str, str]) -> None:
    """Clear the flags with which a user tells git not to report edits, in the copied index only."""
    listed = _git(new, "ls-files", "-v", "-z", variables=view)
    flagged = [entry[2:] for entry in listed.split("\0") if entry and entry[0] not in "HM"]
    # A sparse checkout flags the files that it leaves out. They are not deleted.
    present = os.fsencode("\0".join(path for path in flagged if os.path.lexists(new / path)))
    # In one call git would use only one of the two.
    for flag in ("--no-assume-unchanged", "--no-skip-worktree") if present else ():
        _git(new, "update-index", flag, "-z", "--stdin", stdin=present, variables=view)


def _copy_project(root: Path, target: Path) -> set[str]:
    worktrees = root / _git(root, "rev-parse", "--git-common-dir").rstrip("\n") / "worktrees"
    left_out: set[str] = set()

    def leave_out(folder: str, names: list[str]) -> list[str]:
        found = []
        for name in names:
            path = os.path.join(folder, name)
            is_folder = os.path.isdir(path)
            if (
                name == ".git"
                or (is_folder and (name in CACHES or name == RESULTS_FOLDER))
                or (is_folder and _is_worktree(path, worktrees))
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


def _remove(copy: Path, path: Path) -> bool:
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


def _remove_task_file(copy: Path, root: Path, prefix: str, name: str) -> set[str]:
    if os.path.isabs(name):
        path = copy / os.path.relpath(os.path.realpath(name), root)
    else:
        path = copy / prefix / name
    # A link to a task file goes together with the file.
    targets = (path.parent.resolve() / path.name, path.resolve())
    inside = [target.relative_to(copy) for target in targets if target.is_relative_to(copy)]
    return {str(target) for target in inside if _remove(copy, target)}


def _repair_links(copy: Path, root: Path) -> None:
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


def _start_repository(copy: Path) -> None:
    _git(copy, "init", "-q", "-b", "main", "--template=")
    with (copy / ".git" / "config").open("a") as config:
        config.write(REPOSITORY_CONFIG)
    # Store the files as they are, without the filters of .gitattributes.
    (copy / ".git" / "info").mkdir(exist_ok=True)
    (copy / ".git" / "info" / "attributes").write_text(
        "* -text -filter -ident -working-tree-encoding\n"
    )
    _git(copy, "add", "-A")
    identity = ("-c", "user.name=hel", "-c", "user.email=hel@localhost")
    _git(copy, *identity, "commit", "-q", "--allow-empty", "-m", "Project files")


def _cache_folder(root: Path) -> Path:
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


def _git(cwd: Path, *args: str, stdin: bytes = b"", variables: dict[str, str] | None = None) -> str:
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
    env = terminal_variables() | {"GIT_OPTIONAL_LOCKS": "0"} | (variables or {})
    try:
        result = subprocess.run(command, cwd=cwd, env=env, input=stdin, capture_output=True)
    except FileNotFoundError:
        raise CheckError("git is not installed") from None
    if result.returncode:
        raise CheckError(f"git: {result.stderr.decode('utf-8', 'replace').strip()}")
    return os.fsdecode(result.stdout)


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
