"""Which two versions a check compares, and what it says about them before it asks for consent."""

from __future__ import annotations

import json
import os
import re
import shlex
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


def move(made: Project, before: str, after: str) -> None:
    (made.root / after).parent.mkdir(parents=True, exist_ok=True)
    (made.root / before).rename(made.root / after)


def lines(name: str) -> str:
    """Enough text for git to recognise the file under another name."""
    return "".join(f"# line {number} of {name}\n" for number in range(20))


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
    assert result["old"]["branch"] is None
    assert f'Old version: {result["old"]["commit"][:7]} "work"\n' in output.err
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


def test_the_current_branch_is_not_a_place_that_the_work_has_left(project, capsys) -> None:
    """The usual reason is an edit that is already committed on main."""
    made = project(old=same("0"), new=same("1"))
    made.commit()

    reason = plan(capsys, "--old", "main")["reason"]

    head = made.git("rev-parse", "HEAD")[:7]
    assert f'{head} "work", your current commit, which is also in main (now at {head})' in reason
    assert "If the edit is already committed, that is the commit before it: hel check" in reason
    assert reason.index("--old HEAD~1") < reason.index("--old main")


@pytest.mark.parametrize("depth", [["--depth=1"], ["--single-branch"]])
def test_a_clone_without_the_old_commit(project, tmp_path, monkeypatch, capsys, depth) -> None:
    """The message names one command that brings every commit and every branch."""
    made = project(old=same("0"), new=same("1"))
    made.git("checkout", "-q", "-b", "edit")
    made.commit()
    made.git("checkout", "-q", "main")
    made.git("commit", "-q", "--allow-empty", "-m", "later")
    clone = Project(tmp_path / "clone", made.log)
    source = f"file://{made.root}"
    made.git("clone", "-q", *depth, "--branch=edit", source, str(clone.root))
    monkeypatch.chdir(clone.root)

    reasons = [plan(capsys, "--old", name)["reason"] for name in ("main", "origin/main", "HEAD~7")]

    for reason in reasons:
        assert ("shallow clone" if depth == ["--depth=1"] else "only some branches") in reason
        assert ("fetch-depth: 0" in reason) == (depth == ["--depth=1"])
    (fix,) = {re.search("`(git remote .*?)`", reason)[1] for reason in reasons}
    for command in fix.split(" && "):
        clone.git(*shlex.split(command)[1:])
    for name in ("HEAD~1", "origin/main"):
        assert "no terminal" in plan(capsys, "--old", name)["reason"]
    assert "--old origin/main" in plan(capsys, "--old", "main")["reason"]
    assert "git branch --all" in plan(capsys, "--old", "HEAD~7")["reason"]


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
    move(made, "tests/old_judge.py", "tests/judge.py")
    made.write("tests/reset.py", "changed")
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
                "tests/reset.py",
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
    assert ("move what both need to a file of its own" in said) == bool(names)
    assert "hel check --old main" in said
    assert made.starts() == []


@pytest.mark.parametrize(
    "more", ["scorer: python judge.py --policy=prompt.txt\n", "reset: test -f prompt.txt\n"]
)
def test_a_file_that_the_scorer_names_can_belong_to_the_agent(project, capsys, more: str) -> None:
    """The agent opens its prompt itself, so its command does not name it."""
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    settings(made, "python agent.py", more)
    for name in ("judge.py", "prompt.txt", "other.txt"):
        made.write(name, "old")
    made.commit()
    made.write("prompt.txt", "new")
    said = "The edit changed only files that `scorer` or `reset` names (1): prompt.txt."

    for options in ([], ["--old-file", "other.txt", "--new-file", "prompt.txt"]):
        result = plan(capsys, *options)
        assert "no terminal" in result["reason"]
        assert said in result["warnings"][1]
    made.write("other.txt", "new")
    assert len(plan(capsys)["warnings"]) == 1
    settings(made, "python agent.py prompt.txt", more)
    made.commit()
    made.write("prompt.txt", "newer")
    assert len(plan(capsys)["warnings"]) == 1


def test_a_file_that_can_be_executed_now_is_another_file(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    undo_edit(made)
    made.write("tool.sh", "")
    made.commit()
    (made.root / "tool.sh").chmod(0o755)

    assert "no terminal" in plan(capsys)["reason"]


@pytest.mark.parametrize("command", ["python agent.py", "npx tsx agent.py"])
@pytest.mark.parametrize("more", ["no other file", "a new file", "a staged file"])
def test_a_commit_without_the_agent_is_no_old_version(
    project, capsys, command: str, more: str
) -> None:
    """The usual first check: the repository has a commit, and the agent is not in it. The current
    entry file without the other files of the agent would lose to the whole agent."""
    made = project(old=same("0"), new=same("0"))
    settings(made, command)
    made.git("rm", "-q", "--cached", "agent.py", "hel.yaml", "tasks.jsonl", "script.json")
    made.write("README.md", "")
    made.git("add", "README.md")
    made.git("commit", "-q", "--amend", "-m", "init")
    made.git("rm", "-q", "--cached", "README.md")
    made.git("commit", "-q", "-m", "work")
    (made.root / "README.md").unlink()
    if more == "no other file":
        (made.root / "script.json").unlink()
    if more == "a staged file":
        made.git("add", "script.json")

    reason = plan(capsys)["reason"]

    assert "There is no old agent to compare with" in reason
    assert '"work", has no agent.py, which the agent command names, and the edit' in reason
    assert "Commit the agent, edit it after that" in reason
    assert "does not belong" not in reason


def test_new_files_next_to_a_new_entry_file_get_a_warning(project, capsys) -> None:
    """HEL cannot tell whether the edit added them or the whole agent is new."""
    made = project(old=same("0"), new=same("0"))
    made.git("rm", "-q", "--cached", "agent.py")
    made.git("commit", "-q", "-m", "without the entry file")
    said = "The old version also lacks other new files (1): rules.md. If they belong to an agent"

    assert not any("other new files" in warning for warning in plan(capsys)["warnings"])
    made.write("rules.md", "")

    assert any(warning.startswith(said) for warning in plan(capsys)["warnings"])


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
        ("ask.ts", "bot.ts", "npx tsx bot.ts", "npx tsx ask.ts"),
        ("ask.md", "bot.md", "make agent RULES=./bot.md", "make agent RULES=./ask.md"),
        ("src/a/ask.py", "src/a/bot.py", "python -m a.bot", "python -m a.ask"),
        ("lib/b/c.py", "lib/b/d.py", "env PYTHONPATH=lib python -m b.d",
         "env PYTHONPATH=lib python -m b.c"),
    )  # fmt: skip
    for before, *_ in cases:
        made.write(before, lines(before))
    made.commit()
    for before, after, *_ in cases:
        move(made, before, after)
        made.write(after, lines(before) + "# edited\n")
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
    for command in ("make agent", "bash -c 'python new.py'", "python -c 'import new'"):
        settings(made, command)

        result = plan(capsys)

        assert result["old"]["agent"] == command
        assert len(result["warnings"]) == 1


def test_a_command_can_hold_a_whole_prompt(project, capsys) -> None:
    """No file has such a long name, and asking for one is an error of the system."""
    prompt = "You are a careful assistant. " * 100
    made = project(old=same("0"), new=same("0"))
    settings(made, f"python agent.py --system '{prompt}'", f"scorer: python -c '{prompt}'\n")
    made.commit()
    made.script("newer", same("0"))

    assert "no terminal" in plan(capsys)["reason"]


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


def test_the_folder_of_the_agent_was_a_file(project, monkeypatch, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    made.write("bot", "a program")
    made.commit()
    (made.root / "bot").unlink()
    settings(made, "make agent", path="bot/hel.yaml")
    made.write("bot/tasks.jsonl", (made.root / "tasks.jsonl").read_text())
    monkeypatch.chdir(made.root / "bot")

    assert "cannot start in bot, because it has a file in its place" in plan(capsys)["reason"]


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


# Right only with its prompt, with settings that git ignores and with its own old settings.
MOVED_AGENT = """
import json, pathlib
found = [pathlib.Path(name).is_file() and pathlib.Path(name).read_text() for name in
         ("prompt.txt", ".env", "data/links/key", "local.txt")]
right = found == ["good", "ignored", "ignored", "committed"]
right = right and pathlib.Path("data/links").is_symlink()
print(json.dumps({"output": "right" if right else "wrong"}))
"""


@pytest.mark.parametrize("committed", ["with settings", "without settings"])
@pytest.mark.parametrize(
    ("before", "after"), [("bot", "agents/bot"), ("", "bot"), ("bot", ""), ("bot", "other")]
)
def test_the_old_version_has_all_its_files_after_a_move(
    project, monkeypatch, capsys, before: str, after: str, committed: str
) -> None:
    """Without them it would look worse than it was, and the edit of the prompt broke the agent."""
    made = project(old=same("0", tasks=1), new=same("0", tasks=1))
    for path in made.root.iterdir():
        if path.name != ".git":
            path.unlink()
    files = {
        "agent.py": lines("agent.py") + MOVED_AGENT,
        "rules.txt": lines("rules.txt"),
        "prompt.txt": "good",
        "local.txt": "committed",
        "state": "a file, and later a folder",
        "tasks.jsonl": '{"input": "before", "expected": "the edit"}\n',
    }
    if committed == "with settings":
        files["hel.yaml"] = f"agent: {PYTHON} agent.py\ntasks: tasks.jsonl\n"
    for name, text in files.items():
        made.write(os.path.join(before, name), text)
    made.write("other/README.md", "This folder stays.")
    made.commit()
    for name in files:
        move(made, os.path.join(before, name), os.path.join(after, name))
    (made.root / after / "state").unlink()
    made.write(".gitignore", ".env\ndata\nlocal.txt\nstate\ntasks.jsonl\n")
    for name in (".env", "data/key", "local.txt", "state/file"):
        made.write(os.path.join(after, name), "ignored")
    (made.root / after / "data" / "links").symlink_to(".")
    made.write(os.path.join(after, "prompt.txt"), "bad")
    made.write(os.path.join(after, "tasks.jsonl"), '{"input": "q", "expected": "right"}\n')
    settings(made, f"{PYTHON} agent.py", path=os.path.join(after, "hel.yaml"))
    monkeypatch.chdir(made.root / after)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (1, 0)
    assert (result["old"]["folder"], result["new"]["folder"]) == (before or ".", after or ".")
    said = f"The old version starts in {before or 'the project folder'}, where HEL found the agent"
    assert said in result["warnings"][1]
    answers = {os.path.join(folder, "tasks.jsonl") for folder in (before, after)}
    assert answers <= set(result["left_out"])


def test_a_program_that_git_ignores_is_not_the_entry_file(project, monkeypatch, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (made.root / "hel.yaml").unlink()
    made.write(".gitignore", "node_modules\n")
    made.write("ask/src/ask.ts", lines("ask.ts"))
    made.commit()
    made.write("ask/node_modules/.bin/run", "")
    move(made, "ask", "bot")
    move(made, "bot/src/ask.ts", "bot/src/bot.ts")
    move(made, "tasks.jsonl", "bot/tasks.jsonl")
    settings(made, "./node_modules/.bin/run src/bot.ts", path="bot/hel.yaml")
    monkeypatch.chdir(made.root / "bot")

    old = plan(capsys)["old"]

    assert (old["agent"], old["folder"]) == ("./node_modules/.bin/run src/ask.ts", "ask")


def test_an_entry_file_that_moved_alone_starts_where_the_agent_does(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (made.root / "hel.yaml").unlink()
    made.write("src/bot.py", lines("bot.py"))
    made.write("prompt.txt", "It stays where it is.")
    made.commit()
    move(made, "src/bot.py", "bot.py")
    settings(made, "python bot.py")

    old = plan(capsys)["old"]

    assert (old["agent"], old["folder"]) == ("python src/bot.py", ".")


def test_a_start_folder_that_the_old_version_lacks_is_named(project, monkeypatch, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (made.root / "hel.yaml").unlink()
    made.commit()
    move(made, "tasks.jsonl", "evals/tasks.jsonl")
    move(made, "agent.py", "bot.py")
    settings(made, "python ../bot.py", path="evals/hel.yaml")
    monkeypatch.chdir(made.root / "evals")

    result = plan(capsys)

    assert (result["old"]["agent"], result["old"]["folder"]) == ("python ../agent.py", "evals")
    assert "The old version has no folder evals, where the agent starts" in result["warnings"][1]


@pytest.mark.parametrize(
    ("moves", "place", "expected"),
    [
        ({"a/sales": None, "a/support": "a/help"}, "a/help", "a/support"),
        ({"a/sales": "a/y", "a/support": "a/x"}, "a/x", "a/support"),
        ({"a": "b"}, "b/support", "a/support"),
    ],
)
@pytest.mark.parametrize("command", ["python agent.py", "make agent"])
def test_equal_agents_do_not_take_the_place_of_each_other(
    project, monkeypatch, capsys, moves, place: str, expected: str, command: str
) -> None:
    """Two agents differ only in their prompt and tasks. Git pairs equal files in any order."""
    made = project(old=same("0"), new=same("0"))
    for name in ("sales", "support"):
        settings(made, command, path=f"a/{name}/hel.yaml")
        made.write(f"a/{name}/agent.py", lines("agent.py"))
        made.write(f"a/{name}/prompt.txt", lines(f"the prompt of {name}"))
        made.write(f"a/{name}/tasks.jsonl", (made.root / "tasks.jsonl").read_text())
    made.commit()
    for before, after in moves.items():
        if after:
            move(made, before, after)
        else:
            shutil.rmtree(made.root / before)
    made.write(f"{place}/prompt.txt", lines("the prompt of support") + "edited")
    monkeypatch.chdir(made.root / place)

    assert plan(capsys)["old"]["folder"] == expected


def test_settings_of_a_deleted_agent_do_not_move_another_one(project, monkeypatch, capsys) -> None:
    """Git takes the new settings of one agent for those of the other one."""
    made = project(old=same("0"), new=same("0"))
    settings(made, "python agent.py", path="other/hel.yaml")
    (made.root / "hel.yaml").unlink()
    made.write("other/agent.py", "")
    made.write("bot/agent.py", lines("agent.py"))
    made.commit()
    shutil.rmtree(made.root / "other")
    settings(made, "python agent.py")
    made.script("newer", same("0"))

    assert plan(capsys)["old"]["folder"] == "."
    move(made, "bot", "helper")
    for name in ("hel.yaml", "tasks.jsonl"):
        move(made, name, f"helper/{name}")
    monkeypatch.chdir(made.root / "helper")
    assert plan(capsys)["old"]["folder"] == "bot"


def test_settings_that_moved_without_the_agent(project, monkeypatch, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    settings(made, "python agent.py", f"# {lines('settings')}")
    made.commit()
    (made.root / "hel.yaml").unlink()
    move(made, "tasks.jsonl", "evals/tasks.jsonl")
    settings(made, "python ../agent.py --fast", path="evals/hel.yaml")
    monkeypatch.chdir(made.root / "evals")

    old = plan(capsys)["old"]

    assert (old["agent"], old["folder"]) == ("python agent.py", ".")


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


@pytest.mark.parametrize("link", ["file", "folder", "folder with a link"])
def test_answers_behind_a_link_with_a_full_path_are_left_out(
    project, tmp_path, capsys, link: str
) -> None:
    """Such a link leads out of the copy. In a run it leads to the working folder, so the agent
    would find the answers at their usual path."""
    made = project(old=same("0"), new=same("0"))
    text = (made.root / "tasks.jsonl").read_text()
    (made.root / "tasks.jsonl").unlink()
    if link == "file":
        made.write("data/tasks.jsonl", text)
        (made.root / "tasks.jsonl").symlink_to(made.root / "data" / "tasks.jsonl")
        expected = {"tasks.jsonl", "data/tasks.jsonl"}
    else:
        made.write("data/tasks.jsonl", text)
        (made.root / "evals").symlink_to(made.root / "data")
        settings(made, "python agent.py")
        settings_text = (made.root / "hel.yaml").read_text()
        made.write("hel.yaml", settings_text.replace("tasks.jsonl", "evals/tasks.jsonl"))
        expected = {"data/tasks.jsonl"}
        if link == "folder with a link":
            move(made, "data/tasks.jsonl", "../answers.jsonl")
            (made.root / "data" / "tasks.jsonl").symlink_to(tmp_path / "answers.jsonl")
    made.commit()
    made.script("newer", same("0"))

    assert set(plan(capsys)["left_out"]) == {".git", *expected}


def test_a_task_file_that_was_a_link_to_another_one(project, capsys) -> None:
    """The commit has no settings, and in it the link leads to other answers."""
    made = project(old=same("0"), new=same("0"))
    (made.root / "hel.yaml").unlink()
    for name in ("v1.jsonl", "v2.jsonl"):
        made.write(name, (made.root / "tasks.jsonl").read_text())
    (made.root / "tasks.jsonl").unlink()
    (made.root / "tasks.jsonl").symlink_to("v1.jsonl")
    made.commit()
    (made.root / "tasks.jsonl").unlink()
    (made.root / "tasks.jsonl").symlink_to("v2.jsonl")
    settings(made, "python agent.py")
    made.script("newer", same("0"))

    assert plan(capsys)["left_out"] == [".git", "tasks.jsonl", "v1.jsonl", "v2.jsonl"]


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
    # The submodule does not ignore them, and HEL leaves them out of both copies.
    inside.write("a/__pycache__/tool.pyc", "")
    assert "no terminal" in plan(capsys)["reason"]
    inside.write("notes.txt", "")
    said = plan(capsys)["reason"]
    assert "(1): libs/tool. New files in them (1): libs/tool/notes.txt. Delete those" in said
    (inside.root / "notes.txt").unlink()
    inside.write("tool.py", "second")
    said = plan(capsys)["reason"]
    assert "cannot bring back the old files of a submodule" in said
    assert "(1): libs/tool. Commit the change" in said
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


def test_the_old_version_of_a_program_can_be_started(project, capsys) -> None:
    made = project(old=same("0", tasks=1), new=same("0", tasks=1))
    settings(made, "./agent.sh")
    for name, answer in (("v1.sh", "wrong"), ("agent.sh", "right")):
        made.write(name, f'#!/bin/sh\necho \'{{"output": "{answer}"}}\'\n')
    (made.root / "agent.sh").chmod(0o755)

    assert main(["check", "--yes", "--old-file", "v1.sh", "--new-file", "agent.sh"]) == 3

    assert "The old version: 0 of 1 runs correct; crashes 0" in capsys.readouterr().out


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
            "to a file of its own. Name two versions of a file that the agent uses.",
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


@pytest.mark.parametrize("missing", ["blob:none", "tree:0"])
def test_a_clone_without_old_files_is_not_filled_by_hel(
    project, tmp_path, monkeypatch, capsys, missing: str
) -> None:
    """In a partial clone git would fetch what is missing, and HEL only reads."""
    made = project(old=same("0"), new=same("0"))
    # Git 2.50 crashes in such a fetch, unless the changed file comes first.
    for text in ("old", "new"):
        made.write("a.txt", text)
        made.commit()
    made.git("config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "clone"
    made.git("clone", "-q", f"--filter={missing}", f"file://{made.root}", str(clone))
    monkeypatch.chdir(clone)
    before = snapshot(clone)

    reason = plan(capsys, "--old", "HEAD~1")["reason"]

    assert "git fetch --refetch --no-filter" in reason
    assert snapshot(clone) == before
