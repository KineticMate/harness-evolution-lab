"""Both versions run from copies, and the user's project stays as it was."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest
from check_project import Project, same, snapshot, tasks_text

from hel.cli import main

# Writes down what a run finds in its folder: every file outside .git with its content, and
# what git says there.
EXPLORER = """
import json, os, pathlib, subprocess

def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout

here = pathlib.Path.cwd()
files = {}
for folder, names, found in os.walk(here):
    if ".git" in names:
        names.remove(".git")
    for name in found + [n for n in names if (pathlib.Path(folder) / n).is_symlink()]:
        path = pathlib.Path(folder) / name
        text = "-> " + os.readlink(path) if path.is_symlink() else path.read_text()
        files[str(path.relative_to(here))] = text
seen = {
    "folder": str(here), "PWD": os.environ["PWD"], "files": files,
    "commits": git("rev-list", "--all", "--count").strip(), "remote": git("remote"),
    "status": git("status", "--porcelain"), "top": git("rev-parse", "--show-toplevel").strip(),
    "own commit": git("-c", "user.name=a", "-c", "user.email=a", "commit", "--allow-empty", "-mx"),
}
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(json.dumps(seen) + "\\n")
print(json.dumps({"output": "right"}))
"""


def explore(made: Project) -> tuple[dict, dict]:
    """What the first run of the old and of the new version finds."""
    main(["check", "--yes"])
    seen = [json.loads(line) for line in made.starts()]
    old = next(run for run in seen if '"old"' in run["files"]["script.json"])
    new = next(run for run in seen if '"new"' in run["files"]["script.json"])
    return old, new


def test_the_old_version_is_the_commit_and_the_new_one_the_current_files(project) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=EXPLORER)
    made.git("checkout", "-q", "--", "script.json")
    for name in ("same.txt", "edited.txt", "deleted.txt", "renamed.txt", "staged.txt", "a/b.txt"):
        made.write(name, "committed")
    made.write(".gitignore", ".env\n*.local\n")
    made.commit()
    made.script("new", same("1", tasks=1))
    made.write("edited.txt", "edited")
    (made.root / "deleted.txt").unlink()
    (made.root / "renamed.txt").rename(made.root / "moved.txt")
    made.write("staged.txt", "staged")
    made.write("forced.local", "new, although ignored")
    made.git("add", "staged.txt")
    made.git("add", "-f", "forced.local")
    made.write("folder/untracked.txt", "untracked")
    made.write(".env", "ignored")

    old, new = explore(made)

    common = {"agent.py", "hel.yaml", "script.json", ".gitignore", "same.txt", "a/b.txt", ".env"}
    kept = {"edited.txt", "staged.txt"}
    assert set(old["files"]) == common | kept | {"deleted.txt", "renamed.txt"}
    assert set(new["files"]) == common | kept | {
        "moved.txt", "forced.local", "folder/untracked.txt",
    }  # fmt: skip
    assert {old["files"][name] for name in kept} == {"committed"}
    assert (new["files"]["edited.txt"], new["files"]["staged.txt"]) == ("edited", "staged")
    assert old["files"][".env"] == new["files"][".env"] == "ignored"


def test_an_edit_that_git_was_told_not_to_report_is_an_edit(
    project, tmp_path, monkeypatch, capsys
) -> None:
    """The old version would keep the edit, and HEL would compare the new version with itself."""
    made = project(old=same("0"), new=same("1"))
    made.git("checkout", "-q", "--", ".")
    for name in ("deleted.txt", "notes.txt", "outside-the-sparse-checkout.txt"):
        made.write(name, "committed")
    made.commit()
    made.script("new", same("1"))
    made.write("notes.txt", "edited")
    for name in ("deleted.txt", "outside-the-sparse-checkout.txt"):
        (made.root / name).unlink()
    made.git("update-index", "--assume-unchanged", "deleted.txt", "notes.txt")
    made.git("update-index", "--skip-worktree", "script.json", "outside-the-sparse-checkout.txt")
    # With this setting git writes a part of every index into the user's repository.
    (tmp_path / "gitconfig").write_text("[core]\n\tsplitIndex = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    before = snapshot(made.root)

    assert main(["check", "--yes"]) == 0

    assert "Changed files (3): deleted.txt, notes.txt, script.json\n" in capsys.readouterr().err
    assert snapshot(made.root) == before


def test_a_sparse_checkout(project, monkeypatch, capsys) -> None:
    """A commit changed a file that the user does not have, so neither version gets it. To read
    such an index git writes new objects, also in a check."""
    made = project(old=same("0"), new=same("0"))
    made.git("checkout", "-q", "--", ".")
    names = ("agent.py", "hel.yaml", "script.json", "tasks.jsonl")
    (made.root / "bot").mkdir()
    made.git("mv", *names, "bot")
    made.write("backend/server.py", "old")
    made.commit()
    made.write("backend/server.py", "new")
    made.commit()
    made.git("sparse-checkout", "set", "--cone", "--sparse-index", "bot")
    monkeypatch.chdir(made.root / "bot")

    assert main(["check", "--old", "HEAD~1"]) == 2
    assert "No file changed" in capsys.readouterr().err

    made.write("bot/script.json", "{}")
    made.git("add", "-A")
    objects = {path: path.read_bytes() for path in made.root.glob(".git/objects/*/*")}
    assert main(["check", "--old", "HEAD~1"]) == 2
    assert "Changed files (1): bot/script.json\n" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in made.root.glob(".git/objects/*/*")} == objects


def test_old_files_get_the_line_ends_of_the_old_attributes(project, capsys) -> None:
    agent = """
import json, pathlib
found = [path.read_bytes() for path in pathlib.Path().glob("*.md")]
print(json.dumps({"output": "right" if found == [b"old\\n"] * 9 else "wrong"}))
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    for version, ends in (("old", "lf"), ("new", "crlf")):
        made.write(".gitattributes", f"*.md text eol={ends}\n")
        for number in range(9):
            made.write(f"{number}.md", f"{version}\n")
        if version == "old":
            made.commit()

    assert main(["check", "--yes"]) == 3

    assert "The old version: 1 of 1 runs correct" in capsys.readouterr().out


def test_what_could_leak_or_mislead_is_left_out_and_listed(project, capsys) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=EXPLORER)
    # The commit names another task file, and the current one is a link to a third file.
    (made.root / "tasks.jsonl").rename(made.root / "real.jsonl")
    (made.root / "tasks.jsonl").symlink_to("real.jsonl")
    made.git("checkout", "-q", "--", "script.json")
    settings = (made.root / "hel.yaml").read_text()
    made.write("hel.yaml", settings.replace("tasks.jsonl", "tests/earlier.jsonl"))
    made.write("tests/earlier.jsonl", tasks_text([{"input": "q0", "expected": "right"}]))
    made.write(".gitignore", ".env\n.claude\n__pycache__\n")
    made.write(".cache/committed", "cached")
    made.commit()
    # Git keeps the path of a worktree as it was typed, also when the folder has moved.
    typed = made.root.with_name("PROJECT")
    trees = Path(".claude", "worktrees")
    made.git("worktree", "add", "-q", str((typed if typed.exists() else made.root) / trees / "a"))
    made.git("worktree", "add", "-q", str(made.root / trees / "b"))
    (made.root / trees / "b").rename(made.root / trees / "moved")
    made.write("hel.yaml", settings)
    made.script("new", same("1", tasks=1))
    for name in ("pkg/__pycache__/a.pyc", "__pycache__/b.pyc", ".cache/c", ".pytest_cache/d"):
        made.write(name, "cached")
    made.write("sub/.hel/results.jsonl", "answers")

    old, new = explore(made)

    expected = {"agent.py", "hel.yaml", "script.json", ".gitignore"}
    assert set(old["files"]) == set(new["files"]) == expected
    listed = capsys.readouterr().err
    assert "committed" not in listed
    for name in (
        ".git", "tasks.jsonl", "real.jsonl", "tests/earlier.jsonl", ".claude/worktrees/a",
        ".claude/worktrees/moved", "__pycache__ (2 folders)", ".cache", ".pytest_cache", "sub/.hel",
    ):  # fmt: skip
        assert name in listed


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
@pytest.mark.parametrize("path", ["pgdata", "pgdata/base"])
def test_what_the_user_cannot_read_is_left_out(project, capsys, path) -> None:
    """On Linux a container with a user of its own leaves such a folder. The agent cannot read it
    either."""
    made = project(old=same("0"), new=same("1"))
    made.write(".gitignore", "pgdata\n")
    made.write("pgdata/base", "private")
    (made.root / path).chmod(0)

    try:
        assert main(["check", "--yes"]) == 0
    finally:
        (made.root / path).chmod(0o700)

    assert f"Left out of both copies (3): .git, {path}, tasks.jsonl\n" in capsys.readouterr().err


def test_a_folder_replaced_by_a_link_does_not_lose_files_behind_the_link(project, tmp_path) -> None:
    made = project(old=same("11", tasks=1), new=same("11", tasks=1), runs=1)
    made.write("data/committed.txt", "x")
    made.commit()
    made.write("data/added.txt", "x")
    made.git("add", "data/added.txt")
    shared = tmp_path / "shared"
    (made.root / "data").rename(shared)
    (made.root / "data").symlink_to(shared)
    (shared / "committed.txt").write_text("changed")

    assert main(["check", "--yes"]) == 3

    assert sorted(os.listdir(shared)) == ["added.txt", "committed.txt"]
    assert (shared / "committed.txt").read_text() == "changed"


def test_each_copy_is_a_repository_with_one_commit_and_nothing_of_the_user(
    project, tmp_path, monkeypatch, capsys
) -> None:
    """The user signs commits, has global hooks and starts the check from a git hook. The agent
    makes a commit of its own."""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=EXPLORER)
    made.git("remote", "add", "origin", "https://example.invalid/agent.git")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("pre-commit", "post-index-change", "reference-transaction", "fsmonitor"):
        (hooks / name).write_text(f"#!/bin/sh\necho {name} >> {tmp_path}/hooks-ran\nexit 1\n")
        (hooks / name).chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(
        f"[core]\n\thooksPath = {hooks}\n\tfsmonitor = {hooks}/fsmonitor\n"
        "[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = false\n"
        "[diff]\n\tautoRefreshIndex = false\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_DIR", str(made.root / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(made.root / ".git" / "index"))

    for run in explore(made):
        assert run["top"] == run["folder"] == run["PWD"]
        assert run["top"].startswith(str(tmp_path / "cache" / "hel" / "check"))
        assert (run["commits"], run["remote"], run["status"]) == ("1", "", "")
        assert "] x" in run["own commit"]
    assert not (tmp_path / "hooks-ran").exists()
    # Without a refresh git lists every file, because the times of a copy are different.
    assert "Changed files (1): script.json\n" in capsys.readouterr().err


def test_a_check_started_by_a_git_command_with_its_own_settings(project, monkeypatch) -> None:
    """Git passes the settings of `git -c` on, and they are stronger than those of a repository."""
    project(old=same("1", tasks=1), new=same("1", tasks=1))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'commit.gpgSign'='true' 'gpg.program'='false'")

    assert main(["check", "--yes"]) == 3


@pytest.mark.parametrize("place", ["repository", "worktree"])
def test_the_users_project_is_the_same_after_a_check(project, monkeypatch, place) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    main_git = made.root / ".git"
    if place == "worktree":
        made.git("checkout", "-q", "--", ".")
        made.git("worktree", "add", "-q", "-b", "edit", str(made.root.parent / "tree"))
        made.root = made.root.parent / "tree"
        monkeypatch.chdir(made.root)
        made.script("new", same("1", tasks=1))
    made.write("staged.txt", "staged")
    made.git("add", "staged.txt")
    made.write("untracked.txt", "untracked")
    # The index now holds an old time for this file. A plain `git status` would write it again.
    os.utime(made.root / "agent.py", (1, 1))
    before = snapshot(made.root), snapshot(main_git)

    assert main(["check", "--yes"]) == 3

    assert (snapshot(made.root), snapshot(main_git)) == before
    status = made.git("status", "--porcelain")
    assert status == " M script.json\nA  staged.txt\n?? untracked.txt\n"


def test_the_agent_starts_in_the_folder_of_the_settings_file(project, monkeypatch) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=EXPLORER)
    made.git("checkout", "-q", "--", ".")
    names = ["hel.yaml", "tasks.jsonl", "agent.py", "script.json"]
    (made.root / "bots").mkdir()
    made.git("mv", *names, "bots")
    settings = (made.root / "bots" / "hel.yaml").read_text()
    task_file = f"tasks: {made.root}/bots/tasks.jsonl"
    made.write("bots/hel.yaml", settings.replace("tasks: tasks.jsonl", task_file))
    made.write("shared.txt", "for all bots")
    made.commit()
    made.write("bots/script.json", json.dumps({"version": "new"}))
    monkeypatch.chdir(made.root / "bots")

    assert main(["check", "--yes"]) == 3

    for run in map(json.loads, made.starts()):
        assert run["folder"] == run["PWD"] == run["top"] + "/bots"
        assert set(run["files"]) == {"hel.yaml", "agent.py", "script.json"}


@pytest.mark.parametrize("tasks_committed", [False, True])
def test_settings_in_a_new_folder_do_not_break_the_old_version(
    project, monkeypatch, capsys, tasks_committed
) -> None:
    """The commit has no such folder, and an agent that cannot start there would look worse."""
    agent = 'print(\'{"output": "right"}\')'
    made = project(old=same("1"), new=same("1"), agent=agent)
    settings = (made.root / "hel.yaml").read_text().replace("agent.py", "../agent.py")
    tasks = (made.root / "tasks.jsonl").read_text()
    (made.root / "hel.yaml").unlink()
    (made.root / "tasks.jsonl").unlink()
    if tasks_committed:
        made.write("evals/tasks.jsonl", tasks)
    made.commit()
    made.write("evals/tasks.jsonl", tasks)
    made.write("evals/hel.yaml", settings)
    made.write("prompt.txt", "the edit")
    monkeypatch.chdir(made.root / "evals")

    assert main(["check", "--yes"]) == 3

    assert "The old version: 8 of 8 runs correct" in capsys.readouterr().out


def test_copies_are_private_and_gone_after_the_check(project, tmp_path) -> None:
    """The agent leaves a folder behind that cannot be deleted without a change of its mode."""
    agent = """
import os, pathlib
home = pathlib.Path.cwd().parents[2]
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{home.stat().st_mode:o} {home.parent.stat().st_mode:o}\\n")
os.makedirs("locked/inside")
os.chmod("locked", 0o500)
print('{"output": "right"}')
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)

    assert main(["check", "--yes"]) == 3

    assert set(made.starts()) == {"40700 40700"}
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []


@pytest.mark.skipif(sys.platform != "darwin", reason="only macOS has this lock")
def test_files_locked_in_finder_do_not_keep_the_copies(project, tmp_path) -> None:
    """One is untracked, so the old version must lose it. The agent locks another one itself."""
    agent = """
import os
open("own.txt", "w").close()
os.chflags("own.txt", 2)
os.chflags(".", 2)
print('{"output": "right"}')
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    made.write("locked/file.txt", "untracked")
    locked = (made.root / "locked" / "file.txt", made.root / "locked")
    for path in locked:
        os.chflags(path, stat.UF_IMMUTABLE)

    try:
        assert main(["check", "--yes"]) == 3
        assert [path.stat().st_flags for path in locked] == [stat.UF_IMMUTABLE] * 2
    finally:
        for path in reversed(locked):
            os.chflags(path, 0)

    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []


def test_a_run_that_puts_a_link_in_place_of_its_folder(project, tmp_path) -> None:
    """HEL deletes the link and does not touch the folder behind it."""
    agent = """
import os, pathlib
here = pathlib.Path.cwd().parent
here.rename(here.with_name("renamed-" + here.name))
here.symlink_to(pathlib.Path(os.environ["AGENT_LOG"]).with_name("shared"))
print('{"output": "right"}')
"""
    project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    shared = tmp_path / "shared"
    (shared / "inside").mkdir(parents=True)
    for folder in (shared, shared / "inside"):
        folder.chmod(0o755)

    assert main(["check", "--yes"]) == 3

    assert [f.stat().st_mode & 0o777 for f in (shared, shared / "inside")] == [0o755, 0o755]
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []


def test_copies_that_cannot_be_deleted_are_named(project, tmp_path, capsys) -> None:
    """The agent forbids changes in the folder that holds the copies of all checks. The next check
    tries again."""
    agent = """
import os, pathlib
os.chmod(pathlib.Path.cwd().parents[3], 0o500)
print('{"output": "right"}')
"""
    project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)

    assert main(["check", "--yes"]) == 3

    place = tmp_path / "cache" / "hel" / "check"
    place.chmod(0o700)
    (left,) = (path for path in place.iterdir() if path.is_dir())
    assert f"some copies are still in {left}" in capsys.readouterr().err

    assert main(["check"]) == 2

    assert os.listdir(place) == []


def test_copies_go_to_the_home_folder_by_default(project, tmp_path, monkeypatch) -> None:
    """The XDG rules say that a relative path must be ignored. Many programs that read a folder skip
    each file whose full path has a hidden part, and macOS has a place without one."""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=EXPLORER)
    monkeypatch.setenv("XDG_CACHE_HOME", "tmp")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    main(["check", "--yes"])

    caches = "Library/Caches" if sys.platform == "darwin" else ".cache"
    for run in map(json.loads, made.starts()):
        assert run["folder"].startswith(str(tmp_path / "home" / caches / "hel" / "check"))


def test_a_cache_folder_inside_the_project_is_refused(project, monkeypatch, capsys) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    monkeypatch.setenv("XDG_CACHE_HOME", str(made.root / "tmp"))

    assert main(["check", "--yes"]) == 2

    assert "XDG_CACHE_HOME" in capsys.readouterr().err
    assert not (made.root / "tmp").exists()
