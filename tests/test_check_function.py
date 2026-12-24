"""``agent: file.py:function`` calls a Python function with the contract of a command."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from check_project import same

from hel.cli import main

# Every kind of answer that a function can give. The input of a task names the function's branch.
FUNCTION = """
import sys
from decimal import Decimal

def ask(task):
    kind = task["input"]
    if kind == "text":
        return "right"
    if kind == "metadata":
        return [task["metadata"], sorted(task)]
    if kind == "nothing":
        return None
    if kind == "answer with cost":
        return {"output": "right", "cost_usd": 0.01}
    if kind == "cost that is no number":
        return {"output": "right", "cost_usd": float("nan")}
    if kind == "cost without a JSON form":
        return {"output": "right", "cost_usd": Decimal("0.01")}
    if kind == "other dictionary":
        return {"answer": "right"}
    if kind == "prints without a line end":
        print("loading", end="")
        return "right"
    if kind == "prints an answer":
        print('{"output": "a debug line"}')
        return "right"
    if kind == "error":
        return {"error": "no such order"}
    if kind == "exception":
        raise KeyError("lost")
    if kind == "exit":
        sys.exit("gave up")
    if kind == "service failure":
        raise SystemExit(75)
    if kind == "set":
        return {"right"}
    if kind == "NaN":
        return float("nan")
"""


@pytest.fixture
def function_project(project):
    """An agent that is a function, started with the interpreter of these tests."""

    def make(files: dict[str, str], agent: str, tasks: list[dict]):
        made = project(old=same("1", len(tasks)), new=same("1", len(tasks)), tasks=tasks)
        (made.root / "agent.py").unlink()
        for name, text in files.items():
            made.write(name, text)
        made.write("hel.yaml", f"agent: {agent}\ntasks: tasks.jsonl\nruns: 1\n")
        environment = made.root / ".venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", environment], check=True)
        made.write(".gitignore", ".venv\n")
        made.commit()
        made.script("new", {"another": "edit"})
        return made

    return make


def saved(result: dict) -> dict[str, dict]:
    runs = [json.loads(line) for line in Path(result["results"]).read_text().splitlines()]
    return {run["task"]: run for run in runs if run["version"] == "new"}


def test_a_function_has_the_contract_of_a_command(function_project, capsys) -> None:
    right = {
        "text": "right",
        "metadata": [{"user": 7}, ["input", "metadata"]],
        "nothing": None,
        "answer with cost": "right",
        "cost that is no number": "right",
        "cost without a JSON form": "right",
        "other dictionary": {"answer": "right"},
        "prints without a line end": "right",
        "prints an answer": "right",
    }
    failed = ["error", "exception", "exit", "service failure", "set", "NaN"]
    tasks = [
        {"id": kind, "input": kind, "metadata": {"user": 7}, "expected": right.get(kind)}
        for kind in (*right, *failed)
    ]
    function_project({"agent.py": FUNCTION}, "agent.py:ask", tasks)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    runs = saved(result)
    assert {kind: runs[kind]["output"] for kind in right if runs[kind]["passed"]} == right
    assert {kind: runs[kind]["status"] for kind in failed} == {
        "error": "reported_error",
        "exception": "crash",
        "exit": "crash",
        "service failure": "service_failure",
        "set": "crash",
        "NaN": "crash",
    }
    assert runs["answer with cost"]["cost_usd"] == 0.01
    assert "`cost_usd` was not a price in some runs (4), such as " in result["warnings"][-1]
    assert "KeyError: 'lost'" in runs["exception"]["stderr"]
    assert "gave up" in runs["exit"]["stderr"]
    for kind in ("set", "NaN"):
        assert "ask in agent.py returned a value that is not JSON: " in runs[kind]["error"]
    assert result["own_files"]["verified"] is True
    assert result["own_files"]["new"]["python"] == ".venv/bin/python"


@pytest.mark.parametrize(
    ("agent", "files", "expected"),
    [
        (
            "src/bot/agent.py:ask",
            {
                "src/bot/__init__.py": "from .agent import ask\n",
                "src/bot/agent.py": """
import pathlib
from . import tools
import bot.tools
with open("loaded.txt", "a") as log:
    log.write("once ")
def ask(task):
    return [tools.NAME, bot.tools.NAME, pathlib.Path("loaded.txt").read_text()]
""",
                "src/bot/tools.py": "NAME = 'a neighbour'\n",
            },
            ["a neighbour", "a neighbour", "once "],
        ),
        (
            # Names that Python and HEL also have.
            "json.py:ask",
            {
                "json.py": """
import sys
from importlib.util import find_spec
import settings
def ask(task):
    loaded = [name for name in sys.modules if name.startswith("hel")]
    return [settings.NAME, len(sys.argv), loaded, find_spec("judge")]
""",
                "settings.py": "NAME = 'of the project'\n",
            },
            ["of the project", 1, [], None],
        ),
    ],
)
def test_the_file_imports_its_neighbours_as_usual(
    function_project, capsys, agent, files, expected
) -> None:
    function_project(files, agent, [{"id": "a", "input": 1, "expected": expected}])

    main(["check", "--yes", "--json"])

    run = saved(json.loads(capsys.readouterr().out))["a"]
    assert (run["output"], run["error"]) == (expected, None)
