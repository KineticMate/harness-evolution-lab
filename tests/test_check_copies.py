"""Both versions run from copies, and the user's project stays as it was."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from check_project import Project, same, tasks_text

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
    made.git("worktree", "add", "-q", str(made.root / ".claude" / "worktrees" / "other"))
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
        ".git", "tasks.jsonl", "real.jsonl", "tests/earlier.jsonl", ".claude/worktrees/other",
        "__pycache__ (2 folders)", ".cache", ".pytest_cache", "sub/.hel",
    ):  # fmt: skip
        assert name in listed


def test_a_folder_replaced_by_a_link_does_not_lose_files_behind_the_link(project, tmp_path) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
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
    project, tmp_path, monkeypatch
) -> None:
    """The user signs commits, has global hooks and starts the check from a git hook."""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=EXPLORER)
    made.git("remote", "add", "origin", "https://example.invalid/agent.git")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text(f"#!/bin/sh\ntouch {tmp_path}/hook-ran\nexit 1\n")
    (hooks / "pre-commit").chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(
        f"[core]\n\thooksPath = {hooks}\n[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = false\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_DIR", str(made.root / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(made.root / ".git" / "index"))

    for run in explore(made):
        assert run["top"] == run["folder"] == run["PWD"]
        assert run["top"].startswith(str(tmp_path / "cache" / "hel" / "check"))
        assert (run["commits"], run["remote"], run["status"]) == ("1", "", "")
    assert not (tmp_path / "hook-ran").exists()


def snapshot(folder: Path) -> dict[str, tuple]:
    """Every file with its content, mode and time of the last change."""
    state = {}
    for path in sorted(folder.rglob("*")):
        if ".hel" not in path.relative_to(folder).parts:
            stat = path.lstat()
            content = path.read_bytes() if path.is_file() else b""
            state[str(path)] = (stat.st_mode, stat.st_mtime_ns, content)
    return state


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


def test_copies_are_private_and_gone_after_the_check(project, tmp_path) -> None:
    """The agent leaves a folder behind that cannot be deleted without a change of its mode."""
    agent = """
import os, pathlib
home = pathlib.Path.cwd().parents[1]
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{home.stat().st_mode:o} {home.parent.stat().st_mode:o}\\n")
os.makedirs("locked/inside")
os.chmod("locked", 0o500)
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)

    assert main(["check", "--yes"]) == 3

    assert set(made.starts()) == {"40700 40700"}
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []


def test_copies_go_to_the_home_folder_by_default(project, tmp_path, monkeypatch) -> None:
    """The XDG rules say that a relative path must be ignored."""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=EXPLORER)
    monkeypatch.setenv("XDG_CACHE_HOME", "tmp")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    main(["check", "--yes"])

    for run in map(json.loads, made.starts()):
        assert run["folder"].startswith(str(tmp_path / "home" / ".cache" / "hel" / "check"))


def test_a_cache_folder_inside_the_project_is_refused(project, monkeypatch, capsys) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    monkeypatch.setenv("XDG_CACHE_HOME", str(made.root / "tmp"))

    assert main(["check", "--yes"]) == 2

    assert "XDG_CACHE_HOME" in capsys.readouterr().err
    assert not (made.root / "tmp").exists()


@pytest.mark.parametrize("commits", [False, True])
def test_a_folder_without_a_commit_gets_an_explanation(
    project, tmp_path, monkeypatch, capsys, commits
) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    folder = tmp_path / "fresh"
    folder.mkdir()
    for name in ("hel.yaml", "tasks.jsonl", "agent.py"):
        (folder / name).write_bytes((made.root / name).read_bytes())
    if commits:
        subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    monkeypatch.chdir(folder)

    assert main(["check", "--yes"]) == 2

    assert "Commit the agent first" in capsys.readouterr().err
