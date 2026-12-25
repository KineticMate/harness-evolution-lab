"""Finished runs are saved in ``.hel/``, for the user only."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import quote

import pytest
from check_project import Project, Terminal, same

from hel.check import command
from hel.cli import main


def saved_runs(made: Project) -> list[dict]:
    (path,) = (made.root / ".hel").glob("*.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_each_run_is_saved_as_soon_as_it_has_finished(project, capsys) -> None:
    """The runs of one task wait until every other finished run lies in the user's .hel folder."""
    agent = """
import json, os, pathlib, sys, time

def saved():
    results = pathlib.Path(os.environ["AGENT_LOG"]).parent.glob("project/.hel/*.jsonl")
    return sum(len(path.read_text().splitlines()) for path in results)

if json.load(sys.stdin)["input"] == "q0":
    log = pathlib.Path(os.environ["AGENT_LOG"])
    expected = 7 if log.exists() else 6
    log.touch()
    while saved() < expected:
        time.sleep(0.01)
print(json.dumps({"output": "right"}))
"""
    options = {"agent": agent, "settings": "timeout_s: 30\n"}
    made = project(old=same("1", tasks=4), new=same("1", tasks=4), **options)

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert (result["old"]["correct"], result["new"]["correct"]) == (4, 4)
    assert Path(result["results"]).read_text().count("\n") == 8
    run = saved_runs(made)[0]
    assert (run["repeat"], run["status"], run["passed"]) == (0, "answered", True)
    assert run["output"] == "right"
    assert run["task"] in [task["id"] for task in result["tasks"][1:]]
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
        "no_valid_answer": "no valid answer: no JSON object with "
        '"output" or "error" on a line of its own',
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


def test_a_secret_is_found_in_every_form(project, monkeypatch) -> None:
    """The agent prints its secrets as they are, with real line breaks, in JSON and in a URL."""
    agent = """
import json, os, pathlib, sys, urllib.parse
password = os.environ["DB_PASSWORD"]
print(
    pathlib.Path("src/.env").read_text().replace("\\\\n", "\\n"),
    os.environ["MYSQL_PWD"],
    os.environ["AZURE_STORAGE_CONNECTION_STRING"],
    json.dumps(password),
    json.dumps(password, ensure_ascii=False),
    "https://db.invalid/?p=" + urllib.parse.quote(password, safe=""),
    "-----BEGIN RSA PRIVATE KEY-----\\nfrom-a-file\\n-----END RSA PRIVATE KEY-----",
    "true, false, None or null",
    "the end",
    file=sys.stderr,
)
sys.exit(1)
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    password = 'p"a\\ss/wörd'
    monkeypatch.setenv("DB_PASSWORD", password)
    monkeypatch.setenv("MYSQL_PWD", "battery")
    for number, word in enumerate(("true", "false", "None", "null")):
        monkeypatch.setenv(f"TOKENIZERS_PARALLELISM_{number}", word)
    monkeypatch.setenv("AZURE_STORAGE_CONNECTION_STRING", "Name=a;Id=correct")
    made.write(".git/info/exclude", ".env\n")
    # The file starts with a byte-order mark. The empty value must not take the next line.
    env = '\ufeffPIN=horse123\nBASE_URL=\nCODE=staple456\nSIGNER="first-line\\nsecond-line"\n'
    made.write("src/.env", env)

    main(["check", "--yes"])

    stderr = saved_runs(made)[0]["stderr"]
    assert "PIN=[PIN]\nBASE_URL=\nCODE=[CODE]\nSIGNER=" in stderr
    # A switch is no secret, and without these words an error is hard to read.
    assert stderr.endswith(" true, false, None or null the end\n")
    printed = (password, json.dumps(password)[1:-1], quote(password, safe=""), "a\\\\ss/wörd")
    variables = ("battery", "correct", "horse123", "staple456")
    keys = ("first-line", "second-line", "from-a-file")
    for secret in (*printed, *variables, *keys):
        assert secret not in stderr


def test_a_secret_that_holds_the_path_of_the_project(project, monkeypatch, capsys) -> None:
    """The agent gets it with the path of its working folder, and prints that."""
    agent = """
import json, os, pathlib, sys
said = " ".join([os.getcwd(), pathlib.Path(".env").read_text(), os.environ["REPORT_DSN"]])
print(json.dumps({"error": said}))
sys.exit(said)
"""
    made = project(old=same("1"), new=same("1"), agent=agent)
    (made.root.parent / "link").symlink_to(made.root)
    monkeypatch.setenv("PWD", str(made.root.parent / "link"))
    for name, root in (("FILE", made.root), ("TYPED", made.root.parent / "link")):
        with (made.root / ".env").open("a") as file:
            file.write(f"{name}_DSN=password={name.lower()}-hunter2 cert={root}/ca.pem\n")
    monkeypatch.setenv("REPORT_DSN", f"password=shell-hunter2 cert={made.root}/ca.pem")

    main(["check", "--yes", "--json"])

    result = json.loads(capsys.readouterr().out)
    for text in (result["reason"], Path(result["results"]).read_text()):
        assert "hunter2" not in text
        assert "[FILE_DSN]" in text and "[TYPED_DSN]" in text and "[REPORT_DSN]" in text
        assert f"exit code 1: {made.root} FILE_DSN=" in text


def test_the_end_of_a_long_secret_is_not_saved(project, monkeypatch) -> None:
    """HEL reads only the end of a long error output, and it can begin inside a secret."""
    agent = """
import os, sys
sys.exit(("retry " + os.environ["SESSION_TOKEN"] + "\\n") * 80 + "gave up")
"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    monkeypatch.setenv("SESSION_TOKEN", "".join(f"<{i}>" for i in range(400)))

    main(["check", "--yes"])

    stderr = saved_runs(made)[0]["stderr"]
    assert "<399>" not in stderr
    assert stderr.endswith("retry [SESSION_TOKEN]\ngave up\n")


def test_a_results_folder_that_is_a_link_is_refused(project, tmp_path, capsys) -> None:
    """HEL would change the mode and the .gitignore of a folder outside the project."""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    (shared / ".gitignore").write_text("mine")
    (made.root / ".hel").symlink_to(shared)

    assert main(["check", "--yes"]) == 2

    assert ".hel is a link" in capsys.readouterr().err
    assert made.starts() == []
    assert (shared.stat().st_mode & 0o777, (shared / ".gitignore").read_text()) == (0o755, "mine")


def test_progress_is_shown_in_a_terminal(project, monkeypatch) -> None:
    """Both versions report a service failure. From the first one on, the total includes the repeat
    of the pair, once."""
    project(old=same("s1", tasks=1), new=same("s1", tasks=1), runs=1)
    terminal = Terminal()
    monkeypatch.setattr(sys, "stderr", terminal)

    main(["check", "--yes"])

    progress = "".join(f"\r{count} of 4 runs finished" for count in (1, 2, 3, 4))
    assert f"{progress}\n" in terminal.getvalue()


@pytest.mark.parametrize(
    ("moment", "options"), [("_change", []), ("_points", []), ("_change", ["--json"])]
)
def test_ctrl_c_while_the_result_is_put_together(
    project, monkeypatch, capsys, moment, options
) -> None:
    """The edit is better and every run has finished, but a stopped check has no verdict."""

    def interrupted(*_: object) -> None:
        raise KeyboardInterrupt

    project(old=same("0"), new=same("1"))
    monkeypatch.setattr(command, moment, interrupted)

    assert main(["check", "--yes", *options]) == 2

    output = capsys.readouterr()
    reason = "Stopped after 16 of 16 runs. Cost: unknown."
    if options:
        result = json.loads(output.out)
        assert (result["verdict"], result["reason"]) == (None, reason)
        assert not {"tasks", "difference", "interval", "improved"} & set(result)
        assert set(result["new"]) == {"agent", "folder", "service_failures"}
    else:
        assert output.out == ""
        assert output.err.endswith(f"No verdict. {reason}\n")
