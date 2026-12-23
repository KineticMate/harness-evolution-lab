"""Which two versions a check compares, and what it says about them before it asks for consent."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable

import pytest
from check_project import Project, same

from hel.cli import main

# Without -S each start of Python takes twice as long.
PYTHON = f"{sys.executable} -S"
# Right when it gets the word "new", as a flag such as --model would change a real agent.
FLAG_AGENT = (
    'import sys\nprint(\'{"output": "%s"}\' % ("right" if "new" in sys.argv else "wrong"))\n'
)


def settings(made: Project, agent: str, more: str = "", *, path: str = "hel.yaml") -> None:
    made.write(path, f"agent: {agent}\ntasks: tasks.jsonl\nruns: 1\n{more}")


def undo_edit(made: Project) -> None:
    """The project fixture leaves an edit of script.json behind."""
    made.git("checkout", "-q", "--", ".")


def plan(capsys, *options: str) -> dict:
    """The JSON of a check that stops before consent."""
    assert main(["check", "--json", *options]) == 2
    return json.loads(capsys.readouterr().out)


def test_an_edit_of_a_flag_in_the_agent_command_is_measured(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"), agent=FLAG_AGENT)
    undo_edit(made)
    settings(made, f"{PYTHON} agent.py --model old")
    made.commit()
    settings(made, f"{PYTHON} agent.py --model new")

    assert main(["check", "--yes", "--json"]) == 0

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["verdict"] == "BETTER"
    assert result["changed_files"] == ["hel.yaml"]
    assert result["old"]["agent"] == f"{PYTHON} agent.py --model old"
    assert result["new"]["agent"] == f"{PYTHON} agent.py --model new"
    assert f"The old version starts with: {PYTHON} agent.py --model old\n" in output.err
    assert f"The new version starts with: {PYTHON} agent.py --model new\n" in output.err


@pytest.mark.parametrize(
    ("old", "command", "warning"),
    [
        ("agent: python old.py\ntasks: tasks.jsonl\nfrom_the_future: 1\n", "python old.py", ""),
        ("tasks: tasks.jsonl\n", "python agent.py", "hel.yaml of the old version has no `agent`"),
    ],
)
def test_old_settings_need_neither_an_agent_nor_known_names(
    project, capsys, old: str, command: str, warning: str
) -> None:
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    made.write("hel.yaml", old)
    made.write("old.py", "")
    made.commit()
    settings(made, "python agent.py")
    made.script("new", same("1"))

    result = plan(capsys)

    assert "no terminal" in result["reason"]
    assert (result["old"]["agent"], result["new"]["agent"]) == (command, "python agent.py")
    said = result["warnings"][1:]  # The first one is about real tools.
    assert (warning in said[0]) if warning else said == []


@pytest.mark.parametrize(
    ("old", "reason"),
    [
        ("agent: a\ntasks: [b\n", "line 3: expected"),
        ("just text\n", "line 1: the file must hold settings"),
        ("tasks: tasks.jsonl\nagent: 7\n", "line 2: 'agent' must be text"),
        ("agent: python 'agent.py\n", "line 1: 'agent' is not a complete command"),
        ("agent: a\ntasks: [a, b]\n", "line 2: 'tasks' must be text"),
    ],
)
def test_old_settings_that_hel_cannot_read_end_the_check(project, capsys, old, reason) -> None:
    """HEL would not know how the old version starts and which file holds its answers."""
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    current = (made.root / "hel.yaml").read_text()
    made.write("hel.yaml", old)
    made.commit()
    made.write("hel.yaml", current)

    result = plan(capsys)

    assert f"hel.yaml of the old version, {reason}" in result["reason"]
    assert "--old" in result["reason"]


@pytest.mark.parametrize("name", ["v1", "HEAD~1", "hash"])
def test_a_named_commit_is_the_old_version(project, capsys, name) -> None:
    """The last commit already holds the edit, so without --old nothing would be measured."""
    made = project(old=same("0"), new=same("1"))
    first = made.git("rev-parse", "HEAD").strip()
    made.git("tag", "-a", "-m", "a tag with its own hash", "v1")
    made.commit()

    result = plan(capsys, "--old", first if name == "hash" else name)

    assert result["old"]["commit"] == first
    assert result["changed_files"] == ["script.json"]
    # The command that approves this plan must not compare anything else.
    assert "To approve: hel check --old " in result["reason"]


def test_a_check_of_a_named_commit(project, capsys) -> None:
    made = project(old=same("0"), new=same("1"))
    made.commit()

    assert main(["check", "--yes", "--old", "HEAD~1"]) == 0

    assert "Old version: " + made.git("rev-parse", "--short", "HEAD~1").strip() in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize("name", ["main", "origin/main"])
def test_later_changes_on_main_are_not_blamed_on_the_branch(project, capsys, name) -> None:
    """Main repaired every task after the branch had left it."""
    made = project(old=same("0"), new=same("1"))
    left = made.git("rev-parse", "HEAD").strip()
    made.commit()
    tip = made.git("rev-parse", "HEAD").strip()
    made.git("update-ref", "refs/remotes/origin/main", tip)
    made.git("checkout", "-q", "-b", "edit", left)
    made.script("new", same("0"))
    made.commit()
    made.write("notes.txt", "not committed yet")

    assert main(["check", "--yes", "--json", "--old", name]) == 3

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["unchanged"] == 8
    assert (result["changed_files"], result["untracked_files"]) == (["script.json"], ["notes.txt"])
    assert result["old"]["commit"] == left
    assert (result["old"]["branch"], result["old"]["branch_commit"]) == (name, tip)
    assert (
        f'Old version: {left[:7]} "work", where your work left {name} (now at {tip[:7]})\n'
        in output.err
    )


def test_a_name_that_does_not_lead_to_one_commit_gets_the_fix(project, capsys) -> None:
    made = project(old=same("0"), new=same("1"))
    made.write("prompt", "a file")
    made.git("branch", "prompt")
    made.git("branch", "v1")
    made.git("tag", "v1")
    made.git("update-ref", "refs/remotes/origin/release", "HEAD")
    made.git("checkout", "-q", "--orphan", "island")
    made.git("commit", "-q", "-m", "without a parent")
    made.git("checkout", "-q", "-f", "main")
    made.script("new", same("1"))

    for name, reason, fix in (
        ("nowhere", "no commit, tag or branch 'nowhere'", "git branch --all"),
        ("-x", "no commit, tag or branch '-x'", "git branch --all"),
        ("main..v1", "no commit, tag or branch 'main..v1'", "git branch --all"),
        ("release", "no commit, tag or branch 'release'", "--old origin/release"),
        ("agent.py", "'agent.py' is a file", "--old-file agent.py --new-file PATH"),
        ("prompt", "both refs/heads/prompt and a file", "--old refs/heads/prompt"),
        ("prompt", "both refs/heads/prompt and a file", "--old-file prompt --new-file PATH"),
        ("v1", "both refs/heads/v1 and refs/tags/v1", "--old refs/heads/v1"),
        ("island", "island and your current commit have no common commit", "--old HASH"),
    ):
        said = plan(capsys, f"--old={name}")["reason"]
        assert reason in said
        assert fix in said
    assert "no terminal" in plan(capsys, "--old", "refs/heads/prompt")["reason"]


@pytest.mark.parametrize("name", ["HEAD~1", "origin/main"])
def test_a_shallow_clone_without_the_old_commit(
    project, tmp_path, monkeypatch, capsys, name
) -> None:
    made = project(old=same("0"), new=same("1"))
    made.git("checkout", "-q", "-b", "edit")
    made.commit()
    made.git("checkout", "-q", "main")
    made.git("commit", "-q", "--allow-empty", "-m", "later")
    source, depth = f"file://{made.root}", ("--depth=1", "--no-single-branch")
    made.git("clone", "-q", *depth, "--branch=edit", source, str(tmp_path / "clone"))
    monkeypatch.chdir(tmp_path / "clone")

    reason = plan(capsys, "--old", name)["reason"]

    assert "shallow clone" in reason
    assert "git fetch --unshallow" in reason
    assert "fetch-depth: 0" in reason


def without_git(made: Project) -> None:
    shutil.rmtree(made.root / ".git")


@pytest.mark.parametrize("options", [[], ["--old", "main"]])
@pytest.mark.parametrize("repository", [False, True])
def test_without_an_earlier_version_hel_names_two_ways_to_go_on(
    project, capsys, repository, options
) -> None:
    made = project(old=same("0"), new=same("1"))
    without_git(made)
    if repository:
        made.git("init", "-q", "-b", "main")

    assert main(["check", "--yes", *options]) == 2

    said = capsys.readouterr().err
    assert ("has no commit yet" if repository else "is not in a git repository") in said
    assert "Commit the agent, edit it after that" in said
    assert "hel check --old-file PATH --new-file PATH" in said
    assert made.starts() == []


def test_a_repository_that_git_refuses_is_not_called_missing(project, capsys) -> None:
    made = project(old=same("0"), new=same("1"))
    made.write(".git/HEAD", "damaged")

    assert "git: fatal: " in plan(capsys)["reason"]


JUDGED = "scorer: python tests/judge.py --rubric=tests/rubric.md .\nreset: python -m tests.reset\n"


def edit_the_test(made: Project) -> None:
    """Tasks, scorer, reset and settings, and the scorer of the old version under its old name."""
    settings(made, "python agent.py", JUDGED + "timeout_s: 7\n")
    (made.root / "tests" / "old_judge.py").rename(made.root / "tests" / "judge.py")
    for name in ("tests/rubric.md", "tests/reset.py"):
        made.write(name, "changed")
    made.write("tasks.jsonl", '{"input": "new", "expected": "new"}\n')


def delete_a_committed_cache(made: Project) -> None:
    shutil.rmtree(made.root / ".cache")
    shutil.rmtree(made.root / "sub" / ".hel")


@pytest.mark.parametrize(
    ("edit", "names"),
    [
        pytest.param(lambda made: None, [], id="nothing"),
        pytest.param(
            edit_the_test,
            [
                "hel.yaml", "tasks.jsonl", "tests/judge.py", "tests/old_judge.py",
                "tests/reset.py", "tests/rubric.md",
            ],
            id="only the test",
        ),
        pytest.param(delete_a_committed_cache, [], id="files that hel leaves out"),
    ],
)  # fmt: skip
def test_hel_does_not_compare_an_agent_with_itself(
    project, capsys, edit: Callable[[Project], None], names: list[str]
) -> None:
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    settings(made, "python   agent.py", JUDGED.replace("judge.py", "old_judge.py"))
    for name in ("tests/old_judge.py", "tests/reset.py", "tests/rubric.md"):
        made.write(name, "old")
    for name in (".cache/a", "sub/.hel/b"):
        made.write(name, "committed by mistake")
    made.commit()
    edit(made)

    assert main(["check", "--yes"]) == 2

    said = capsys.readouterr().err
    assert "Nothing to compare" in said
    assert (f"({len(names)}): {', '.join(names)}" in said) if names else "No file changed" in said
    assert "hel check --old main" in said
    assert made.starts() == []


def test_the_entry_file_counts_also_when_it_is_the_scorer(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    settings(made, f"{PYTHON} agent.py", f"scorer: {PYTHON} agent.py judge\n")
    made.commit()
    made.write("agent.py", "# edited")

    assert "no terminal" in plan(capsys)["reason"]
