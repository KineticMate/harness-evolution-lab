"""Finished runs are saved in ``.hel/``, for the user only."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from check_project import Project, Terminal, same

from hel.cli import main


def saved_runs(made: Project) -> list[dict]:
    (path,) = (made.root / ".hel").glob("*.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_each_run_is_saved_as_soon_as_it_has_finished(project, capsys) -> None:
    """Every run writes down how many runs lie in the user's .hel folder at its start."""
    agent = """
import json, os, pathlib
results = pathlib.Path(os.environ["PROJECT"], ".hel").glob("*.jsonl")
saved = sum(len(path.read_text().splitlines()) for path in results)
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{saved}\\n")
print(json.dumps({"output": "right"}))
"""
    made = project(old=same("1", tasks=3), new=same("1", tasks=3), agent=agent)

    main(["check", "--yes", "--json"])

    assert made.starts() == ["0", "1", "2", "3", "4", "5"]
    result = json.loads(capsys.readouterr().out)
    assert Path(result["results"]).read_text().count("\n") == 6
    run = saved_runs(made)[0]
    assert (run["repeat"], run["status"], run["passed"]) == (0, "answered", True)
    assert (run["output"], run["task"]) == ("right", result["tasks"][0]["id"])
    assert run["version"] in ("old", "new")


def test_results_are_private_and_git_does_not_see_them(project) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    status = made.git("status", "--porcelain", "--untracked-files=all")

    main(["check", "--yes"])
    main(["check", "--yes"])

    assert made.git("status", "--porcelain", "--untracked-files=all") == status
    assert not (made.root / ".gitignore").exists()
    results = made.root / ".hel"
    assert results.stat().st_mode & 0o777 == 0o700
    files = list(results.glob("*.jsonl"))
    assert [path.stat().st_mode & 0o777 for path in files] == [0o600, 0o600]


def test_error_output_is_saved_for_failed_runs_only(project) -> None:
    agent = """
import json, sys
question = json.load(sys.stdin)["input"]
print("start of the log " + "x" * 5000 + " end of the log", file=sys.stderr)
if question == "q1":
    sys.exit(3)
if question != "q2":
    print(json.dumps({"error": "no quota"} if question == "q3" else {"output": "right"}))
"""
    made = project(old=same("1", tasks=4), new=same("1", tasks=4), agent=agent)

    main(["check", "--yes"])

    new = [run for run in saved_runs(made) if run["version"] == "new"]
    errors = {run["status"]: run["error"] for run in new}
    assert errors == {
        "answered": None,
        "crash": "exit code 3",
        "no_valid_answer": "no valid answer",
        "reported_error": "no quota",
    }
    for run in new:
        if run["status"] == "answered":
            assert run["stderr"] == ""
        else:
            assert len(run["stderr"]) == 4096
            assert run["stderr"].endswith("x end of the log\n")


def test_secret_values_are_not_saved(project, monkeypatch) -> None:
    """The last 4 KB begin inside the first secret, so cutting first would keep its end."""
    agent = """
import json, os, pathlib, sys
env = pathlib.Path(".env").read_text()
end = f"Traceback {env} Bearer abcdef123456 sk-ant-0123456789abcdef"
sys.stderr.write(os.environ["SERVICE_API_KEY"] + "x" * (4090 - len(end)) + end)
print(json.dumps({"error": "refused " + os.environ["SERVICE_API_KEY"]}))
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    monkeypatch.setenv("SERVICE_API_KEY", "from-the-shell-1234")
    made.write(
        ".env",
        "DEBUG=1\nexport DB='postgres://me:pw@db/x'  # main\nPASSWORD=hunter2\n"
        'TWO="double quoted"\n',
    )
    made.write(".git/info/exclude", ".env\n")

    main(["check", "--yes"])

    saved = "".join(path.read_text() for path in (made.root / ".hel").glob("*.jsonl"))
    assert "Traceback" in saved
    assert "DEBUG=1" in saved
    for secret in ("shell-1234", "1234", "pw@db", "hunter2", "double quoted", "abcdef"):
        assert secret not in saved
    assert "refused [SERVICE_API_KEY]" in saved


def test_progress_is_shown_in_a_terminal(project, monkeypatch) -> None:
    project(old=same("1", tasks=1), new=same("1", tasks=1))
    terminal = Terminal()
    monkeypatch.setattr(sys, "stderr", terminal)

    main(["check", "--yes"])

    assert "2 of 2 runs finished" in terminal.getvalue()
