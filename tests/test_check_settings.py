"""Mistakes in ``hel.yaml`` and the task file are reported before the agent starts."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hel.check.judge import MIN_GROUPS
from hel.cli import main

GOOD = "agent: python agent.py\ntasks: tasks.jsonl\n"
TASK = '{"input": "a", "expected": "b"}\n'


@pytest.fixture()
def refused(tmp_path, monkeypatch, capsys):
    """Run a check with one broken file and return the message."""
    monkeypatch.chdir(tmp_path)
    files = {
        "hel.yaml": GOOD,
        "tasks.jsonl": TASK,
        "agent.py": "import pathlib\npathlib.Path('started').touch()\n",
    }

    def run(name: str, text: str | bytes) -> str:
        for file, content in {**files, name: text}.items():
            data = content if isinstance(content, bytes) else content.encode()
            (tmp_path / file).write_bytes(data)
        assert main(["check", "--yes"]) == 2
        assert sorted(path.name for path in tmp_path.iterdir()) == sorted(files)
        output = capsys.readouterr()
        assert output.out == ""
        return str(output.err)

    return run


@pytest.mark.parametrize(
    ("text", "line", "reason"),
    [
        (GOOD + "scorre: judge.py\n", 3, "unknown setting 'scorre'"),
        (GOOD + "runs: 0\n", 3, "'runs' must be a whole number of at least 1"),
        (GOOD + "runs: yes\n", 3, "'runs' must be a whole number of at least 1"),
        (GOOD + "parallel: 0\n", 3, "'parallel' must be a whole number of at least 1"),
        (GOOD + "parallel: 1.5\n", 3, "'parallel' must be a whole number of at least 1"),
        (GOOD + "timeout_s: -1\n", 3, "'timeout_s' must be a number above 0"),
        (GOOD + "timeout_s: .inf\n", 3, "'timeout_s' must be a number above 0"),
        (GOOD + "timeout_s: 2147484\n", 3, "'timeout_s' must be a number above 0 and at most"),
        (GOOD + "cost_limit_usd: 0\n", 3, "'cost_limit_usd' must be a number above 0"),
        (GOOD + "cost_limit_usd: 1000000000\n", 3, "above 0 and below 1000000000, such as 2.50"),
        (GOOD + "cost_limit_usd: .inf\n", 3, "'cost_limit_usd' must be a number above 0"),
        (GOOD + "cost_limit_usd: yes\n", 3, "'cost_limit_usd' must be a number above 0"),
        (GOOD + "cost_per_run_usd: -0.1\n", 3, "'cost_per_run_usd' must be a number of at least 0"),
        (GOOD + "cost_per_run_usd: 5 USD\n", 3, "of at least 0 and below 1000000000, such as"),
        (GOOD + "tasks: other.jsonl\n", 3, "'tasks' is set twice"),
        ("tasks: tasks.jsonl\n", 1, "'agent' is missing"),
        ("agent: python agent.py\n", 1, "'tasks' is missing"),
        ("tasks: tasks.jsonl\nagent: 7\n", 2, "'agent' must be text"),
        ("tasks: tasks.jsonl\nagent: python 'agent.py\n", 2, "No closing quotation"),
        ("tasks: tasks.jsonl\nagent: src/bot.py:ask\n", 2, "there is no file src/bot.py"),
        ("agent: python agent.py\ntasks: nowhere.jsonl\n", 2, "nowhere.jsonl"),
        (GOOD + "scorer: true\n", 3, "'scorer' must be text"),
        (GOOD + "reset:\n", 3, "'reset' must be text"),
        (GOOD + "scorer: python 'judge.py\n", 3, "'scorer' is not a complete command"),
        (GOOD + "scorer: judge.py:score\n", 3, "only 'agent' can name a function"),
        ("agent: a\ntasks: [b\n", 3, "expected"),
        ("just text\n", 1, "must hold settings"),
        ("", 1, "must hold settings"),
    ],
)
def test_a_mistake_in_the_settings(refused, text: str, line: int, reason: str) -> None:
    message = refused("hel.yaml", text)

    assert f"hel.yaml, line {line}: " in message
    assert reason in message


@pytest.mark.parametrize(
    ("text", "line", "reason"),
    [
        (TASK + "\n{'input': 1}\n", 3, "not valid JSON"),
        (TASK + '{"input": NaN, "expected": 1}\n', 2, "not valid JSON"),
        (TASK.encode() + b'{"input": "\xff"}\n', 2, "not UTF-8"),
        (TASK + "[1, 2]\n", 2, "must be a JSON object"),
        (TASK + '{"expected": "b"}\n', 2, "'input' is missing"),
        (TASK + '{"input": "c"}\n', 2, "'expected' is missing. Only a `scorer` in hel.yaml"),
        (TASK + '{"input": "c", "expected": 1, "gruop": "x"}\n', 2, "unknown key 'gruop'"),
        (TASK + '{"input": "c", "expected": 1, "group": ["x"]}\n', 2, "'group' must be text"),
        (TASK + '{"input": "c", "expected": 1, "category": ["x"]}\n', 2, "'category' must be text"),
        (TASK + '{"input": "c", "expected": 1, "id": ""}\n', 2, "'id' must be text"),
        (TASK + '{"input": "c", "expected": 1, "metadata": 3}\n', 2, "'metadata' must be"),
        (TASK + "\n" + TASK, 3, "the same task as line 1"),
        (
            '{"id": 1, "input": "c", "expected": 1}\n{"id": "1", "input": "d", "expected": 1}\n',
            2,
            "id '1' is already used in line 1",
        ),
        ("\n", 1, "no tasks"),
    ],
)
def test_a_broken_task_line(refused, text: str | bytes, line: int, reason: str) -> None:
    message = refused("tasks.jsonl", text)

    assert f"tasks.jsonl, line {line}: " in message
    assert reason in message


def test_without_a_settings_file_hel_shows_an_example(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)

    assert main(["check"]) == 2

    message = capsys.readouterr().err
    assert "no hel.yaml" in message
    assert "agent: python3 agent.py" in message
    assert "agent: agent.py:ask" in message
    assert '"expected":' in message
    assert f"at least {MIN_GROUPS} different tasks" in message
    assert "exit code 75" in message
    assert "`scorer: python3 judge.py`" in message
    assert '{"pass": false, "broken_rules": ["name"]}' in message
    assert 'no grade for an answer, it prints\n{"pass": null}' in message
    assert "`reset: python3 reset.py`" in message
    assert '{"output": "4", "cost_usd": 0.002}' in message
    assert "`cost_per_run_usd: 0.002`" in message
    assert "`cost_limit_usd: 5`" in message
    assert "`hel check --old main`" in message
    assert "`hel check --old-file PATH --new-file PATH`" in message


def test_windows_users_are_pointed_to_wsl(refused, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")

    assert "WSL" in refused("hel.yaml", GOOD)


def test_the_message_for_windows_needs_nothing_that_windows_lacks(tmp_path) -> None:
    program = """
import signal, subprocess, sys, tempfile, zipfile
for name in ("SIGHUP", "SIGKILL", "SIGQUIT"):
    delattr(signal, name)
from hel.cli import main
sys.platform = "win32"
sys.modules["fcntl"] = None
sys.exit(main(["check"]))
"""
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    command = [sys.executable, "-c", program]
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)

    assert (result.returncode, "WSL" in result.stderr) == (2, True), result.stderr
