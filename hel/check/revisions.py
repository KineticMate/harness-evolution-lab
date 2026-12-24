"""The old version in the user's git repository: which commit it is, and its files (ADR-0022).

In the user's repository git only reads.
"""

from __future__ import annotations

import os
import shutil
from contextlib import suppress
from pathlib import Path, PurePath
from typing import NamedTuple

from hel.check.copies import CACHES, RESULTS_FOLDER, Edit, GitError, git, list_names, remove
from hel.check.settings import CheckError

NO_OLD_VERSION = (
    "HEL needs an old version to compare your files with. There are two ways to go on. Commit the "
    "agent, edit it after that and run `hel check` again. Or compare two versions of one file: "
    "hel check --old-file PATH --new-file PATH"
)


_CACHED = {*CACHES, RESULTS_FOLDER}


class Project(NamedTuple):
    root: Path
    folder: str  # of the settings file, from the root
    worktrees: Path | None  # where git notes the other worktrees


class Revision(NamedTuple):
    commit: str
    subject: str
    branch: str | None = None  # the name that the user gave, if it is one of a branch
    branch_commit: str | None = None  # where that branch is now
    is_current: bool = False  # the branch has every commit of the current work

    @property
    def text(self) -> str:
        text = f'{self.commit[:7]} "{self.subject}"'
        if self.branch and self.branch_commit:
            branch = f"{self.branch} (now at {self.branch_commit[:7]})"
            if self.is_current:
                return f"{text}, your current commit, which is also in {branch}"
            text += f", where your work left {branch}"
        return text


def find_project(folder: Path) -> Project | None:
    """The user's repository. None when the folder is in no repository."""
    try:
        root = Path(git(folder, "rev-parse", "--show-toplevel").rstrip("\n"))
    except GitError:
        if any((parent / ".git").exists() for parent in (folder, *folder.parents)):
            raise  # Git refuses a repository, for example because another user owns it.
        return None
    prefix = git(folder, "rev-parse", "--show-prefix").rstrip("/\n")
    common = git(root, "rev-parse", "--git-common-dir").rstrip("\n")
    return Project(root, prefix, root / common / "worktrees")


def find_revision(root: Path, folder: Path, name: str) -> Revision:
    """The commit with this name. For a branch, the commit where the current work left it."""
    commit = _commit(root, name)
    if commit is None:
        if _commit(root, "HEAD") is None:
            raise CheckError(f"The current branch has no commit yet. {NO_OLD_VERSION}")
        raise CheckError(_unknown_name(root, folder, name))
    if name == "HEAD":
        return _revision(root, commit)
    # Empty for a hash, for `HEAD~2` and for a name with more than one meaning.
    full_name = git(root, "rev-parse", "--symbolic-full-name", name).strip()
    if not full_name:
        places = [f"refs/{kind}/{name}" for kind in ("heads", "tags", "remotes")]
        same = git(root, "for-each-ref", "--format=%(refname)", *places).split()
        if len(same) > 1:
            raise CheckError(f"{name!r} is both {' and '.join(same)}. Write --old {same[0]}.")
    elif (folder / name).is_file():
        raise CheckError(
            f"{name!r} is both {full_name} and a file. For the commit write --old {full_name}, "
            f"and for the file --old-file {name} --new-file PATH."
        )
    if not full_name.startswith(("refs/heads/", "refs/remotes/")):
        return _revision(root, commit)
    try:
        left = git(root, "merge-base", commit, "HEAD").strip()
    except GitError:
        raise CheckError(
            f"{name} and your current commit have no common commit. "
            + (_shallow_clone(root) or "Name the commit to compare with: --old HASH.")
        ) from None
    is_current = left == _commit(root, "HEAD")
    return _revision(root, left)._replace(branch=name, branch_commit=commit, is_current=is_current)


def _revision(root: Path, commit: str) -> Revision:
    # Not `git show`, which needs the files of the commit. A partial clone can lack them.
    subject = git(root, "-c", "log.showSignature=false", "log", "-1", "--format=%s", commit)
    return Revision(commit, subject.strip())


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
        names = "`git log --oneline` and `git branch --all` show names."
        advice = _shallow_clone(root) or _single_branch_clone(root) or names
    return f"There is no commit, tag or branch {name!r} in this repository. {advice}"


def _shallow_clone(root: Path) -> str:
    """What to do when a commit can be missing only here."""
    if git(root, "rev-parse", "--is-shallow-repository").strip() != "true":
        return ""
    return (
        "This is a shallow clone, which lacks older commits and often other branches. Fetch them "
        f"with `{_fetch_all(_remote(root))} --unshallow`, or in GitHub Actions with "
        "`fetch-depth: 0` for actions/checkout."
    )


def _single_branch_clone(root: Path) -> str:
    """The same for a branch. `git clone --depth` makes such a clone too."""
    remote = _remote(root)
    try:
        fetched = git(root, "config", "--get-all", f"remote.{remote}.fetch")
    except GitError:
        return ""  # There is no remote.
    if "*" in fetched:
        return ""
    return f"This clone has only some branches. Fetch the others with `{_fetch_all(remote)}`."


def _remote(root: Path) -> str:
    names = git(root, "remote").split()
    return names[0] if names and "origin" not in names else "origin"


def _fetch_all(remote: str) -> str:
    return f"git remote set-branches {remote} '*' && git fetch {remote}"


def restore_commit(
    root: Path, commit: str, home: Path, old: Path, new: Path, left_out: set[str]
) -> Edit:
    """Bring ``old`` back to the commit."""
    try:
        return _restore_commit(root, commit, home, old, new, left_out)
    except GitError as exc:
        with suppress(GitError):
            git(root, "config", "--get-regexp", r"^remote\..*\.promisor$")
            raise CheckError(
                "This is a partial clone, which lacks files of older commits, and HEL does not "
                f"connect to a server. Fetch them with `git fetch --refetch --no-filter`. ({exc})"
            ) from None
        raise


def _restore_commit(
    root: Path, commit: str, home: Path, old: Path, new: Path, left_out: set[str]
) -> Edit:
    # Git reads the user's repository, but sees the copy as the working files, reads and writes a
    # copy of the index, and stores new objects in a folder of its own.
    view = {
        "GIT_DIR": git(root, "rev-parse", "--absolute-git-dir").rstrip("\n"),
        "GIT_WORK_TREE": str(new),
        "GIT_INDEX_FILE": str(home / "index"),
        "GIT_OBJECT_DIRECTORY": str(home / "objects"),
    }
    index, objects = (
        root / git(root, "rev-parse", "--git-path", name).rstrip("\n")
        for name in ("index", "objects")
    )
    if index.exists():
        shutil.copyfile(index, home / "index")
    (home / "objects" / "info").mkdir(parents=True)
    (home / "objects" / "info" / "alternates").write_text(f"{objects}\n")
    not_here = _show_every_edit(new, view)
    _refuse_changed_submodules(root, commit, view)
    committed = _paths(git(root, "ls-tree", "-r", "--full-tree", "--name-only", "-z", commit))
    changed = _paths(git(new, "diff", "--name-only", "--no-renames", "-z", commit, variables=view))
    changed -= not_here
    for path in changed:
        # The commit can hold a cache that the current files no longer have.
        left_out |= {str(parent) for parent in PurePath(path).parents if parent.name in _CACHED}
    changed -= {path for path in changed if _is_under(path, left_out)}
    others = git(new, "ls-files", "--others", "--exclude-standard", "-z", variables=view)
    untracked = _paths(others) - committed
    # Installed packages belong to both versions, also when no ignore file names them. The
    # environment can also be a link.
    installed = {str(PurePath(path).parent) for path in untracked if path.endswith("/pyvenv.cfg")}
    installed |= {path for path in untracked if (new / path / "pyvenv.cfg").exists()}
    untracked -= {path for path in untracked if _is_under(path, installed)}
    ignored = _paths(git(new, "ls-files", "--others", "-z", variables=view)) - untracked - committed

    renamed = _renamed_files(new, commit, untracked, view)

    for path in (changed | untracked) - committed:
        remove(old, Path(path))
    view |= {"GIT_WORK_TREE": str(old), "GIT_INDEX_FILE": str(home / "old-index")}
    git(old, "read-tree", commit, variables=view)
    restored = sorted(changed & committed)
    # How git writes a file depends on the attributes that it finds in the folder.
    attributes = [path for path in restored if PurePath(path).name == ".gitattributes"]
    for paths in (attributes, restored):
        names = os.fsencode("\0".join(paths))
        command = ("checkout-index", "-f", "-z", "--stdin")
        git(old, *command, stdin=names, variables=view, writes_files=True)
    return Edit(sorted(changed), sorted(untracked), renamed, committed, ignored)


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

    def differ(ignored: str) -> list[str]:
        # In the user's folder, because without its own `.git` a submodule in a copy looks
        # unchanged.
        options = ("--raw", "--no-renames", f"--ignore-submodules={ignored}", "-z")
        place = view | {"GIT_WORK_TREE": str(root)}
        found = git(root, "diff", *options, commit, variables=place).split("\0")
        pairs = zip(found[::2], found[1::2], strict=False)
        return [path for modes, path in pairs if "160000" in modes[:14]]

    changed, new_files = differ("untracked"), []
    for path in differ("none"):
        if path not in changed:
            listed = git(root / path, "ls-files", "--others", "--exclude-standard", "-z")
            # HEL leaves caches out of both copies.
            files = [name for name in _paths(listed) if not _CACHED.intersection(name.split("/"))]
            if files or not listed:
                changed.append(path)
                new_files += [f"{path}/{name}" for name in files]
    if changed:
        what = list_names("Submodules that changed since the old version", sorted(changed)) + "."
        if new_files:
            what += (
                f" {list_names('New files in them', sorted(new_files))}. Delete those that are "
                "not a part of the submodule, or let git ignore them."
            )
        raise CheckError(
            f"HEL cannot bring back the old files of a submodule. {what} Commit the change, in "
            "the submodule and in the project, and edit the agent after that. Or name an old "
            "version with the same submodule: hel check --old REVISION"
        )


def _show_every_edit(new: Path, view: dict[str, str]) -> set[str]:
    """Clear the flags with which a user tells git not to report edits, in the copied index only.
    Return the files that a sparse checkout leaves out. They are not deleted."""
    listed = git(new, "ls-files", "-v", "-z", variables=view)
    flags = {entry[2:]: entry[0] for entry in listed.split("\0") if entry and entry[0] not in "HM"}
    not_here = {
        path for path, flag in flags.items() if flag in "Ss" and not os.path.lexists(new / path)
    }
    names = os.fsencode("\0".join(flags.keys() - not_here))
    # In one call git would use only one of the two.
    for flag in ("--no-assume-unchanged", "--no-skip-worktree") if names else ():
        git(new, "update-index", flag, "-z", "--stdin", stdin=names, variables=view)
    return not_here


def _paths(output: str) -> set[str]:
    return {path for path in output.split("\0") if path}


def _is_under(path: str, folders: set[str]) -> bool:
    return any(str(parent) in folders for parent in (PurePath(path), *PurePath(path).parents))
