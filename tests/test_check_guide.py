"""docs/check.md and the example project: the page is what these tests run."""

from __future__ import annotations

import json
import os
import pty
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from check_project import same, tasks_text

from hel.check.command import EXIT_CODES
from hel.check.settings import Settings
from hel.cli import build_parser, main

REPO = Path(__file__).resolve().parents[1]
PAGE = REPO / "docs" / "check.md"

# With the disk of the tests, as in the fixture `project`.
HEL = f"""#!{sys.executable}
import shutil, sys
sys.path[:0] = {[str(REPO), str(Path(__file__).parent)]!r}
import check_project
shutil.disk_usage = check_project.disk_usage
from hel.cli import main
sys.exit(main())
"""
# In place of the reader's own agent, which the wrapper on the page calls.
MY_AGENT = """
from types import SimpleNamespace

class Agent:
    def run(self, question):
        model = "another model" if question == "q0" else "the model that you want to test"
        return SimpleNamespace(text="right", model=model, cost_usd=0.01)
"""


def section(title: str) -> str:
    _, found, rest = PAGE.read_text().partition(f"\n## {title}\n")
    assert found, f"the page has no section {title!r}"
    return rest.partition("\n## ")[0]


def blocks(text: str, language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)


def test_the_first_check_works_as_the_page_prints_it(tmp_path) -> None:
    first = section("A first check")
    install, *commands = blocks(first, "bash")
    assert "pip install" in install  # The one step that needs the network.
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "hel").write_text(HEL)
    (tmp_path / "bin" / "hel").chmod(0o755)
    path = [str(tmp_path / "bin"), str(Path(sys.executable).parent), os.environ["PATH"]]
    # Not in this repository: if the page loses its `cd`, its `git add -A` must not run here.
    shutil.copytree(REPO / "examples" / "check", tmp_path / "examples" / "check")
    names = ("NAME", "EMAIL")
    identity = {f"GIT_{who}_{name}": "t" for who in ("AUTHOR", "COMMITTER") for name in names}
    # The page copies the example into the home folder.
    env = os.environ | identity | {"HOME": str(tmp_path), "PATH": os.pathsep.join(path)}
    env |= {"XDG_CACHE_HOME": str(tmp_path / "cache"), "AGENT_LOG": str(tmp_path / "agent.log")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull}
    user, terminal = pty.openpty()
    os.write(user, b"y\n")
    try:
        done = subprocess.run(
            ["bash", "-e", "-c", "\n".join(commands)],
            cwd=tmp_path,
            env=env,
            stdin=terminal,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        os.close(user)
        os.close(terminal)

    assert done.returncode == 0, done.stderr
    assert "Start these runs? [y/N]" in done.stderr
    (shown,) = blocks(first, "text")
    lines = shown.splitlines()
    assert lines[0] == done.stdout.splitlines()[0] == "BETTER"
    missing = [line for line in lines if line != "..." and line not in done.stdout.splitlines()]
    assert missing == [], done.stdout
    # The example also has a task without a grade, which the page explains later.
    assert "In 1 of 24 pairs of runs both answers are the same and have no grade." in done.stdout


def test_hel_knows_every_command_on_the_page() -> None:
    page = PAGE.read_text()
    code = "".join(blocks(page, "bash") + blocks(page, "yaml"))
    commands = re.findall(r"`(hel check[^`]*)`", page)
    commands += re.findall(r"^(?:- run: )?(hel check.*)$", code, re.MULTILINE)

    # An interactive zsh takes a comment for more words of the command.
    assert not [block for block in blocks(page, "bash") if re.search(r"\s# ", block)]
    assert {"hel check", "hel check --old main"} < set(commands)
    for command in commands:
        build_parser().parse_args(shlex.split(command)[1:])


def test_the_wrapper_reports_a_cost_and_a_missing_model(project, capsys) -> None:
    made = project(old=same("0"), new=same("0"))
    (wrapper,) = blocks(section("How do I connect my own agent?"), "python")
    made.write("wrapper.py", wrapper)
    made.write("my_agent.py", MY_AGENT)
    made.write("hel.yaml", "agent: wrapper.py:ask\ntasks: tasks.jsonl\nruns: 1\n")
    made.commit()
    made.write("my_agent.py", MY_AGENT + "# edited\n")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert result["old"]["service_failures"] == result["new"]["service_failures"] == 2
    assert result["new"]["average_cost_usd"] == 0.01


def test_the_old_tests_show_an_edit_that_only_changed_the_tests(
    project, monkeypatch, capsys
) -> None:
    made = project(old=same("1"), new=same("1"))
    settings = f"agent: {sys.executable} -S agent.py\ntasks: tasks.jsonl\nruns: 1\n"
    # The agent and its tests lie in a folder of the repository, as in many projects.
    made.write("bot/agent.py", (made.root / "agent.py").read_text())
    made.write("bot/hel.yaml", settings + "scorer: python3 scorer.py\n")
    made.write("bot/scorer.py", (REPO / "examples" / "check" / "scorer.py").read_text())
    made.write("bot/tasks.jsonl", tasks_text([{"input": q, "expected": "right"} for q in same("")]))
    made.write("bot/script.json", json.dumps({"version": "old", "steps": same("11")}))
    made.commit()
    made.git("checkout", "-q", "-b", "work")
    made.write("bot/tasks.jsonl", tasks_text([{"input": q, "expected": "wrong"} for q in same("")]))
    made.write("bot/script.json", json.dumps({"version": "new", "steps": same("00")}))
    made.commit()
    monkeypatch.chdir(made.root / "bot")
    assert main(["check", "--old", "main", "--yes"]) == 0
    (commit,) = re.findall(r"^Old version: (\w+)", capsys.readouterr().err, re.MULTILINE)

    (block,) = blocks(section("Where can HEL mislead me?").replace("\n  ", "\n"), "bash")
    subprocess.run(["bash", "-e", "-c", block.replace("COMMIT", commit)], check=True)
    old_files = dict(re.findall(r"`(tasks|scorer): (.*?)`", section("Where can HEL mislead me?")))
    made.write(
        "bot/hel.yaml",
        settings.replace("tasks.jsonl", old_files["tasks"]) + f"scorer: {old_files['scorer']}\n",
    )

    assert main(["check", "--old", "main", "--yes"]) == 1


def test_the_page_names_every_setting_with_its_default() -> None:
    rows = re.findall(r"^\| `(\w+)` \|.*\| (.*?) \|$", section("All settings"), re.MULTILINE)
    fields = Settings.__dataclass_fields__

    assert [name for name, _ in rows] == list(fields)
    for name, default in rows:
        if type(fields[name].default) in (int, float):
            assert default.startswith(str(fields[name].default)), name


def test_the_page_names_every_exit_code() -> None:
    table = section("How do I use it in a script or in CI?")
    rows = re.findall(r"^\| (\d) \| `?([\w ]+)", table, re.MULTILINE)

    assert {int(code): meaning for code, meaning in rows} == {
        code: verdict or "No verdict" for verdict, code in EXIT_CODES.items()
    }
