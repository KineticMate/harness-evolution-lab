"""Which two versions a check compares, and what it says about them before it asks for consent."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable

import pytest
from check_project import Project, same, snapshot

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


def test_old_settings_that_hel_cannot_read_end_the_check(project, capsys) -> None:
    """HEL would not know how the old version starts and which file holds its answers."""
    made = project(old=same("0"), new=same("0"))
    current = (made.root / "hel.yaml").read_text()
    for old, reason in (
        ("agent: a\ntasks: [b\n", "line 3: expected"),
        ("tasks: tasks.jsonl\nagent: 7\n", "line 2: 'agent' must be text"),
        ("agent: python 'agent.py\n", "line 1: 'agent' is not a complete command"),
        ("agent: a\ntasks: [a, b]\n", "line 2: 'tasks' must be text"),
    ):
        made.write("hel.yaml", old)
        made.commit()
        made.write("hel.yaml", current)

        said = plan(capsys)["reason"]

        assert f"hel.yaml of the old version, {reason}" in said
        assert "Name another old version with --old" in said


def test_a_named_commit_is_the_old_version(project, capsys) -> None:
    """The last commit already holds the edit, so without --old nothing would be measured."""
    made = project(old=same("0"), new=same("1"))
    first = made.git("rev-parse", "HEAD").strip()
    made.git("tag", "-a", "-m", "a tag with its own hash", "v1")
    made.commit()

    for name in (first, "HEAD~1"):
        result = plan(capsys, "--old", name)
        assert result["old"]["commit"] == first
        assert result["changed_files"] == ["script.json"]
    assert main(["check", "--old", "v1"]) == 2
    said = capsys.readouterr().err
    assert f'Old version: {first[:7]} "work"\n' in said
    # The command that approves this plan must not compare anything else.
    assert "To approve: hel check --old v1 --yes\n" in said


def test_later_changes_on_main_are_not_blamed_on_the_branch(project, capsys) -> None:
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

    assert main(["check", "--yes", "--old", "main"]) == 3

    output = capsys.readouterr()
    assert "0 improved, 0 worse, 8 unchanged" in output.out
    hashes = f'Old version: {left[:7]} "work", where your work left main (now at {tip[:7]})\n'
    assert hashes in output.err
    result = plan(capsys, "--old", "origin/main")
    assert (result["changed_files"], result["untracked_files"]) == (["script.json"], ["notes.txt"])
    old = result["old"]
    assert (old["commit"], old["branch"], old["branch_commit"]) == (left, "origin/main", tip)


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
                "linked.yaml", "tasks.jsonl", "tests/judge.py", "tests/old_judge.py",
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
    (made.root / "hel.yaml").rename(made.root / "linked.yaml")
    (made.root / "hel.yaml").symlink_to("linked.yaml")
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


def test_a_renamed_entry_file_starts_from_its_old_file(project, capsys) -> None:
    """The commit has the agent under its old name and no settings."""
    made = project(old=same("0"), new=same("0"))
    (made.root / "hel.yaml").unlink()
    cases = (
        ("ask.py", "bot.py", "python bot.py 'two words'", "python ask.py 'two words'"),
        ("uv/ask.py", "uv/bot.py", "uv run --offline uv/bot.py", "uv run --offline uv/ask.py"),
        ("pkg/ask.py", "pkg/bot.py", "python -X dev -m pkg.bot", "python -X dev -m pkg.ask"),
        ("first/a.py", "first/b.py", "uv run -m first.b", "uv run -m first.a"),
        ("old/__main__.py", "lib/__main__.py", "python -m lib", "python -m old"),
        ("ask.js", "src/bot.js", "node -r ./agent.py src/bot.js", "node -r ./agent.py ./ask.js"),
        ("ask.sh", "bot.sh", "./bot.sh", "./ask.sh"),
        ("call.py", "answer.py", "answer.py:run", "call.py:run"),
    )
    for before, *_ in cases:
        made.write(before, "".join(f"# line {number} of {before}\n" for number in range(20)))
    made.commit()
    for before, after, *_ in cases:
        (made.root / after).parent.mkdir(exist_ok=True)
        text = (made.root / before).read_text()
        (made.root / before).unlink()
        made.write(after, text + "# edited\n")
    for before, after, current, expected in cases:
        settings(made, current)

        result = plan(capsys)

        assert (result["old"]["agent"], result["new"]["agent"]) == (expected, current)
        assert f"{after} is {before} in the old version" in "".join(result["warnings"])


def test_a_rename_does_not_hide_a_drop(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (made.root / "hel.yaml").unlink()
    made.write("ask.py", "# the same line\n" * 9 + 'print(\'{"output": "right"}\')\n')
    made.commit()
    (made.root / "ask.py").unlink()
    made.write("bot.py", "# the same line\n" * 9 + 'print(\'{"output": "wrong"}\')\n')
    settings(made, f"{PYTHON} bot.py")

    assert main(["check", "--yes"]) == 1

    assert f"The old version starts with: {PYTHON} ask.py\n" in capsys.readouterr().err


def test_an_entry_file_that_the_old_version_lacks_is_shared(project, capsys) -> None:
    """The edit of the prompt is measured, and the one of the agent is not."""
    agent = "import json\nprint(json.dumps({'output': open('prompt.txt').read()}))\n"
    made = project(old=same("0"), new=same("0"))
    (made.root / "agent.py").unlink()
    made.write("prompt.txt", "wrong")
    made.commit()
    made.write("src/bot.py", agent)
    made.write("prompt.txt", "right")
    settings(made, f"{PYTHON} src/bot.py")
    made.git("add", "hel.yaml")
    made.git("commit", "-q", "-m", "only the settings")

    assert main(["check", "--yes", "--json"]) == 0

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["old"]["correct"] == 0
    said = (
        "The old version has no src/bot.py, so HEL copies the current one into it. Both versions "
        "share this file, and changes in it are not measured."
    )
    assert said in result["warnings"]
    assert output.err.index(said) < output.err.index("Each version loads its own files")


def test_hel_does_not_guess_an_entry_file(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (made.root / "hel.yaml").unlink()
    made.commit()
    made.write("new.py", "")
    for command in ("make agent", "bash -c 'python new.py'", "python -c new.py"):
        settings(made, command)

        result = plan(capsys)

        assert result["old"]["agent"] == command
        assert len(result["warnings"]) == 1


@pytest.mark.parametrize("before", ["a file", "a link"])
def test_a_shared_entry_file_never_goes_through_a_link(project, tmp_path, capsys, before) -> None:
    """The folder of the agent was something else in the old version."""
    made = project(old=same("0"), new=same("0"))
    outside = tmp_path / "outside"
    outside.mkdir()
    place = made.root / "src"
    if before == "a link":
        place.symlink_to(outside)
    else:
        place.write_text("one kind of text")
    settings(made, "python src/bot.py")
    made.commit()
    place.unlink()
    made.write("src/bot.py", "print(1)")

    assert "has no src/bot.py, and HEL cannot copy" in plan(capsys)["reason"]
    assert list(outside.iterdir()) == []


# Notes where it starts and which files it can find in its repository.
LISTING_AGENT = """
import json, os, pathlib, subprocess
top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout
files = [str(path.relative_to(top.strip())) for path in pathlib.Path(top.strip()).rglob("*.*")]
version = json.loads(pathlib.Path("script.json").read_text())["version"]
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(json.dumps([version, os.path.relpath(os.getcwd(), top.strip()), files]) + "\\n")
print(json.dumps({"output": "right" if version == "new" else "wrong"}))
"""


def listings(made: Project) -> dict[str, tuple[str, set[str]]]:
    """The folder and the files of each version."""
    runs = map(json.loads, made.starts())
    return {
        version: (folder, {f for f in files if f.split("/")[0] != ".git"})
        for version, folder, files in runs
    }


def test_the_old_version_starts_where_its_settings_were(project, monkeypatch, capsys) -> None:
    """The edit moved the agent, and git does not recognise the changed settings. The scorer reads
    a file that a run of either version left in its folder."""
    judge = """
import json, pathlib, sys
run = json.load(sys.stdin)
there = pathlib.Path(run["folder"], "script.json").is_file()
print(json.dumps({"pass": there and run["output"] == "right"}))
"""
    made = project(old=same("0"), new=same("0"), agent=LISTING_AGENT)
    undo_edit(made)
    for name in ("agent.py", "script.json", "tasks.jsonl", "hel.yaml"):
        made.write(f"bot/{name}", (made.root / name).read_text())
        (made.root / name).unlink()
    made.write("other/hel.yaml", "agent: another agent\ntasks: tasks.jsonl\n")
    made.commit()
    for name in ("agent.py", "script.json", "tasks.jsonl"):
        made.write(f"agents/first/{name}", (made.root / "bot" / name).read_text())
    shutil.rmtree(made.root / "bot")
    made.write("agents/first/script.json", '{"version": "new"}')
    made.write("agents/first/judge.py", judge)
    more = f"scorer: {PYTHON} judge.py\n# {'another text ' * 50}\n"
    settings(made, f"{PYTHON} agent.py --fast", more, path="agents/first/hel.yaml")
    monkeypatch.chdir(made.root / "agents" / "first")

    assert main(["check", "--yes"]) == 0

    old, new = listings(made)["old"], listings(made)["new"]
    common = {"other/hel.yaml"}
    assert old == ("bot", common | {"bot/agent.py", "bot/script.json", "bot/hel.yaml"})
    names = ("agent.py", "script.json", "hel.yaml", "judge.py")
    assert new == ("agents/first", common | {f"agents/first/{name}" for name in names})
    said = capsys.readouterr().err
    assert f"The old version starts with: {PYTHON} agent.py (in bot)\n" in said
    assert f"The new version starts with: {PYTHON} agent.py --fast (in agents/first)\n" in said


def test_a_task_file_that_moved_stays_out_of_the_old_version(project, capsys) -> None:
    """The commit has no settings that name it."""
    made = project(old=same("0"), new=same("0"), agent=LISTING_AGENT)
    undo_edit(made)
    text = (made.root / "hel.yaml").read_text()
    (made.root / "hel.yaml").unlink()
    made.commit()
    made.write("evals/questions.jsonl", (made.root / "tasks.jsonl").read_text())
    (made.root / "tasks.jsonl").unlink()
    made.write("hel.yaml", text.replace("tasks.jsonl", "evals/questions.jsonl"))
    made.write("script.json", '{"version": "new"}')

    assert main(["check", "--yes"]) == 0

    files = listings(made)
    assert files["old"] == (".", {"agent.py", "script.json"})
    assert files["new"] == (".", {"agent.py", "script.json", "hel.yaml"})
    assert ".git, evals/questions.jsonl, tasks.jsonl\n" in capsys.readouterr().err


def test_the_same_command_in_another_folder_is_another_agent(project, monkeypatch, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    for folder in ("first", "second"):
        made.write(f"{folder}/agent.py", f"# {folder}")
        made.write(f"{folder}/tasks.jsonl", (made.root / "tasks.jsonl").read_text())
    (made.root / "hel.yaml").rename(made.root / "first" / "hel.yaml")
    made.commit()
    (made.root / "first" / "hel.yaml").rename(made.root / "second" / "hel.yaml")
    monkeypatch.chdir(made.root / "second")

    assert "To approve" in plan(capsys)["reason"]


def test_every_settings_file_that_is_gone_names_a_task_file(project, capsys) -> None:
    """HEL cannot tell which of them belongs to this agent."""
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    for folder in ("first", "second"):
        made.write(f"{folder}/agent.py", f"# {folder}")
        made.write(f"{folder}/answers.jsonl", "the expected answers")
    (made.root / "hel.yaml").unlink()
    text = "agent: python agent.py\ntasks: answers.jsonl\n"
    made.write("first/hel.yaml", text)
    made.write("third/hel.yaml", text.replace("agent.py", "gone.py"))
    made.write("third/answers.jsonl", "the expected answers")
    made.commit()
    (made.root / "first" / "hel.yaml").unlink()
    (made.root / "third" / "hel.yaml").unlink()
    settings(made, "python second/agent.py")

    left_out = plan(capsys)["left_out"]

    assert {"first/answers.jsonl", "third/answers.jsonl"} <= set(left_out)


def test_a_changed_submodule_ends_the_check(project, tmp_path, monkeypatch, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    library = Project(tmp_path / "library", made.log)
    library.root.mkdir()
    library.git("init", "-q", "-b", "main")
    library.write("tool.py", "first")
    library.commit()
    allow = ("-c", "protocol.file.allow=always")
    made.git(*allow, "submodule", "--quiet", "add", str(library.root), "libs/tool")
    made.commit()
    inside = Project(made.root / "libs" / "tool", made.log)
    # The user can tell git not to look at submodules.
    made.git("config", "diff.ignoreSubmodules", "all")
    made.script("new", same("1"))
    # The index now holds an old time for this file. A plain `git status` would write it again.
    os.utime(inside.root / "tool.py", (1, 1))
    before = snapshot(made.root)

    assert plan(capsys)["changed_files"] == ["script.json"]

    assert snapshot(made.root) == before
    assert "(1): libs/tool" in plan(capsys, "--old", "HEAD~1")["reason"]  # It was not there.
    inside.write("tool.py", "second")
    said = plan(capsys)["reason"]
    assert "cannot bring back the old files of a submodule" in said
    assert "(1): libs/tool" in said
    inside.commit()
    assert "(1): libs/tool" in plan(capsys)["reason"]
    made.commit()
    made.script("newer", same("1"))
    assert "no terminal" in plan(capsys)["reason"]


PROMPT_AGENT = """
import json, os, pathlib
with open(os.environ["AGENT_LOG"], "a") as log:
    files = map(pathlib.Path, ("prompt.txt", "v1.txt", "tasks.jsonl", "notes.txt"))
    log.write(json.dumps([file.is_file() and file.read_text() for file in files]) + "\\n")
print(json.dumps({"output": pathlib.Path("prompt.txt").read_text()}))
"""


@pytest.mark.parametrize(("git", "place"), [(False, "inside"), (True, "outside")])
def test_two_versions_of_one_file(project, tmp_path, capsys, git: bool, place: str) -> None:
    """Git ignores this prompt, so no commit has an old version of it."""
    made = project(old=same("0"), new=same("0"), agent=PROMPT_AGENT)
    made.write(".gitignore", "prompt.txt\n")
    made.commit()
    made.write("prompt.txt", "right")
    made.write("notes.txt", "an edit without a commit")
    old = made.root / "v1.txt" if place == "inside" else tmp_path / "v1.txt"
    old.write_text("wrong")
    if not git:
        without_git(made)
    before = snapshot(made.root)

    assert main(["check", "--yes", "--old-file", str(old), "--new-file", "prompt.txt"]) == 0

    assert snapshot(made.root) == before
    kept = "wrong" if place == "inside" else False
    notes = "an edit without a commit"
    assert {tuple(json.loads(line)) for line in made.starts()} == {
        ("wrong", kept, False, notes),
        ("right", kept, False, notes),
    }
    said = capsys.readouterr().err
    assert f"Old version: the current files with {old} in place of prompt.txt\n" in said
    assert "Changed files (1): prompt.txt\n" in said
    assert "Untracked files" not in said
    assert "All other files are the same in both versions, with your uncommitted edits" in said
    assert ("v1.txt also stays where it is, in both copies" in said) == (place == "inside")


def test_two_versions_of_one_file_in_json(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (made.root / "current").symlink_to("prompts")
    made.write("prompts/v2.txt", "new")
    made.write("prompts/v1.txt", "old")

    result = plan(capsys, "--old-file", "prompts/v1.txt", "--new-file", "current/v2.txt")

    assert (result["old"]["file"], result["old"]["commit"]) == ("prompts/v1.txt", None)
    assert (result["changed_files"], result["untracked_files"]) == (["prompts/v2.txt"], [])
    approve = "hel check --old-file prompts/v1.txt --new-file current/v2.txt --yes --json"
    assert result["reason"].endswith(approve)


def test_two_files_that_hel_cannot_compare(project, tmp_path, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (tmp_path / "outside.txt").write_text("outside")
    made.write(".cache/prompt.txt", "left out")
    made.write("v1.json", "an old version")
    for name in ("script.json", "tasks.jsonl", "judge.py"):
        made.write(f"same-{name}", (made.root / name).read_text() if name != "judge.py" else "")
    settings(made, "python agent.py", "scorer: python judge.py\n")
    made.write("judge.py", "")
    old, new = "--old-file", "--new-file"

    for options, reason in (
        ([old, "v1.json"], "--old-file and --new-file belong together"),
        ([new, "v1.json"], "--old-file and --new-file belong together"),
        (["--old", "main", old, "v1.json", new, "script.json"], "either --old or --old-file"),
        (["--old", ""], "no commit, tag or branch ''"),
        ([old, "nowhere", new, "script.json"], "cannot read nowhere: No such file"),
        ([old, ".", new, "script.json"], "cannot read .: Is a directory"),
        ([old, "v1.json", new, "nowhere"], "There is no file nowhere"),
        ([old, "v1.json", new, "."], "There is no file ."),
        ([old, "v1.json", new, "../outside.txt"], "outside.txt lies outside"),
        ([old, "v1.json", new, ".cache/prompt.txt"], "leaves .cache/prompt.txt out of both"),
        ([old, "same-script.json", new, "script.json"], "Nothing to compare: both files hold"),
        ([old, "v1.json", new, "tasks.jsonl"], "does not belong to the agent (1): tasks.jsonl"),
        # In a folder without git, --old would not help.
        (
            [old, "v1.json", new, "judge.py"],
            "does not belong to the agent (1): judge.py. Name two versions of a file that the "
            "agent uses.",
        ),
    ):
        assert reason in plan(capsys, *options)["reason"]
    assert "no terminal" in plan(capsys, old, "v1.json", new, "agent.py")["reason"]


def test_two_versions_of_the_settings_can_differ_in_the_command(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    settings(made, "python agent.py --model old", path="before.yaml")
    settings(made, "python agent.py --model new")

    result = plan(capsys, "--old-file", "before.yaml", "--new-file", "hel.yaml")

    assert result["old"]["agent"] == "python agent.py --model old"
    settings(made, "python agent.py --model old", "timeout_s: 9\n")
    said = plan(capsys, "--old-file", "before.yaml", "--new-file", "hel.yaml")["reason"]
    assert "does not belong to the agent (1): hel.yaml" in said


def test_a_clone_without_old_files_is_not_filled_by_hel(
    project, tmp_path, monkeypatch, capsys
) -> None:
    """In a partial clone git would fetch what is missing, and HEL only reads."""
    made = project(old=same("0"), new=same("0"))
    # Git 2.50 crashes in such a fetch, unless the changed file comes first.
    for text in ("old", "new"):
        made.write("a.txt", text)
        made.commit()
    made.git("config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "clone"
    made.git("clone", "-q", "--filter=blob:none", f"file://{made.root}", str(clone))
    monkeypatch.chdir(clone)
    before = snapshot(clone)

    reason = plan(capsys, "--old", "HEAD~1")["reason"]

    assert "git fetch --refetch --no-filter" in reason
    assert snapshot(clone) == before
