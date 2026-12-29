"""``hel check`` as a real process: signals, child processes and clean output."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from check_project import Project, same

from hel.check import environment, runner
from hel.cli import main

# With the disk of the tests, as in the fixture. A shell script starts a command with `&` so that it
# ignores two signals, and HEL respects that. The tests must not depend on how pytest was started.
START = f"""
import shutil, signal, sys
for number in (signal.SIGINT, signal.SIGQUIT):
    if signal.getsignal(number) == signal.SIG_IGN:
        signal.signal(number, signal.SIG_DFL)
sys.path.insert(0, {str(Path(__file__).parent)!r})
import check_project
shutil.disk_usage = check_project.disk_usage
from hel.cli import main
sys.exit(main())
"""
HEL = [sys.executable, "-c", START, "check"]

# Starts a child that keeps standard output open, and writes down its process id.
CHILD = """
import json, os, subprocess, sys, time
print("noise")
print("noise", file=sys.stderr)
question = json.load(sys.stdin)["input"]
child = subprocess.Popen(["sleep", "60"])
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{child.pid}\\n")
print(json.dumps({"output": "right"}), flush=True)
"""


# Long enough for a busy computer, and shorter than the 60 s after which a forgotten run ends alone.
PATIENCE_S = 30


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + PATIENCE_S
    while not condition():
        assert time.monotonic() < deadline, f"gave up after {PATIENCE_S} s"
        time.sleep(0.02)


def is_gone(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    return False


def copies(tmp_path: Path) -> list[str]:
    return os.listdir(tmp_path / "cache" / "hel" / "check")


def start(made: Project, *options: str) -> subprocess.Popen[str]:
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    return subprocess.Popen(
        [*HEL, *options],
        cwd=made.root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@pytest.mark.parametrize(
    "sent", [["INT"], ["TERM"], ["HUP"], ["QUIT"], ["INT", "TERM"]], ids="+".join
)
def test_a_stopped_check_leaves_no_process_and_no_copy(project, tmp_path, sent) -> None:
    """Four runs hang, each with a child process, when the user stops the check. One of them
    repeats a pair after a service failure, and its second run has not started."""
    agent = (
        CHILD
        + """
if question == "q4":
    with open(os.environ["AGENT_LOG"] + "-q4", "a") as log:
        log.write("x")
        count = log.tell()
    if count < 3:
        sys.exit(75 if count == 1 else 0)
if question > "q3":
    time.sleep(60)
"""
    )
    settings = "cost_per_run_usd: 0.02\ncost_limit_usd: 1\n"
    made = project(old=same("1"), new=same("1"), agent=agent, settings=settings)
    hel = start(made, "--yes", "--json")
    wait_until(lambda: len(made.starts()) == 10 + 4)
    assert len(copies(tmp_path)) == 2  # The folder of the check and its mark.

    # A process that is paused gets all signals at once when it goes on.
    for name in ("STOP", *sent, "CONT"):
        hel.send_signal(signal.Signals[f"SIG{name}"])
    output, progress = hel.communicate(timeout=PATIENCE_S)

    assert hel.returncode == 2
    result = json.loads(output)
    assert result["verdict"] is None
    # The four runs that HEL ended have cost something too.
    assert result["reason"] == (
        "Stopped after 10 of 18 runs. Cost: about USD 0.28. Runs without a cost report (14) count "
        "as USD 0.02 each."
    )
    assert "Traceback" not in progress
    # Counts but no scores, and nothing about the runs that HEL ended itself.
    assert not {"tasks", "difference", "interval"} & set(result)
    failures = [result[version].pop("service_failures") for version in ("old", "new")]
    assert sorted(failures) == [0, 1]
    assert not {"runs", "correct", "crashes"} & (set(result["old"]) | set(result["new"]))
    assert copies(tmp_path) == []
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))
    (saved,) = (made.root / ".hel").glob("*.jsonl")
    assert len(saved.read_text().splitlines()) == 10


# Its helper has a session of its own, so only the agent itself can stop it. It takes a moment.
TIDY = """
import json, os, signal, subprocess, sys, time

def tidy_up(*_):
    time.sleep(0.2)
    helper.kill()
    helper.wait()
    sys.exit(1)

helper = subprocess.Popen(["sleep", "60"], start_new_session=True)
signal.signal(signal.SIGTERM, tidy_up)
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{helper.pid}\\n")
time.sleep(60)
"""
STUBBORN = """
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{os.getpid()}\\n")
time.sleep(60)
"""


@pytest.mark.parametrize("ended", ["by the user", "by the time limit"])
@pytest.mark.parametrize(
    ("agent", "command"),
    [(TIDY, None), (TIDY, "sh run.sh"), (STUBBORN, None)],
    ids=["tidy", "in a script", "stubborn"],
)
def test_an_agent_can_stop_its_helpers_when_hel_ends_a_run(
    project, monkeypatch, ended, agent, command
) -> None:
    """A shell that starts the agent ends before it. An agent that ignores the request ends too."""
    made = project(old=same("1", 4), new=same("1", 4), agent=agent, settings="timeout_s: 1\n")
    settings = (made.root / "hel.yaml").read_text()
    if command:
        made.write("run.sh", f"{sys.executable} -S agent.py\necho the end\n")
        settings = settings.replace(f"{sys.executable} -S agent.py", command)
    if ended == "by the user":
        settings = settings.replace("timeout_s: 1", "timeout_s: 60")
    made.write("hel.yaml", settings)
    made.commit()
    made.write("prompt.txt", "the edit")

    if ended == "by the user":
        hel = start(made, "--yes")
        wait_until(lambda: len(made.starts()) == 4)
        hel.send_signal(signal.SIGINT)
        hel.communicate(timeout=20)
    else:
        if agent == STUBBORN:
            monkeypatch.setattr(runner, "GRACE_S", 0.2)
        main(["check", "--yes"])

    assert made.starts()
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


def test_a_process_in_a_group_of_its_own_ends_with_its_run(project, tmp_path, monkeypatch) -> None:
    """As with `timeout 60 python agent.py` in a script. Small Linux images have no `ps`."""
    agent = CHILD.replace('["sleep", "60"]', '["sleep", "60"], process_group=0')
    made = project(old=same("1", 1), new=same("1", 1), agent=agent)
    programs = tmp_path / "programs"
    programs.mkdir()
    for name in ("git", "sh", "sleep"):
        (programs / name).symlink_to(str(shutil.which(name)))
    monkeypatch.setenv("PATH", str(programs))

    assert main(["check", "--yes"]) == 3

    assert len(made.starts()) == 2
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


def test_a_signal_during_the_start_of_other_runs(project, tmp_path) -> None:
    """Every agent stops HEL as its first action, while HEL still starts the others."""
    agent = "import os, signal, time\nos.kill(os.getppid(), signal.SIGTERM)\ntime.sleep(60)\n"
    made = project(old=same("1"), new=same("1"), agent=agent)
    settings = (made.root / "hel.yaml").read_text()
    made.write("hel.yaml", settings.replace("agent.py", f"agent.py {tmp_path}"))
    hel = start(made, "--yes", "--json")

    output, _ = hel.communicate(timeout=20)

    assert json.loads(output)["reason"] == "Stopped after 0 of 16 runs. Cost: unknown."
    assert copies(tmp_path) == []
    everything = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True)
    assert f"agent.py {tmp_path}" not in everything.stdout


@pytest.mark.parametrize("whole", [True, False])
def test_ctrl_c_during_the_copy_of_a_large_project(
    project, tmp_path, monkeypatch, capsys, whole
) -> None:
    """On macOS one call copies a whole folder, and nothing can interrupt it. Then the next copy
    must not start. Elsewhere HEL stops between two files."""
    settings = "scorer: 'true'\nparallel: 1\n"
    made = project(old=same("1"), new=same("1"), settings=settings)
    copy_tree = environment.copy_tree
    made_folders = []

    def stop_during_the_copy(source, target, copy) -> None:
        if not target.parent.name.isdigit():  # not the folder of a run
            return copy_tree(source, target, copy)
        os.kill(os.getpid(), signal.SIGINT)
        wait_until(lambda: copy.__self__.stopped)
        try:
            shutil.copytree(source, target, copy_function=shutil.copy2 if whole else copy)
        finally:
            made_folders.append((target.parents[1].name, (target / "agent.py").exists()))

    monkeypatch.setattr(environment, "copy_tree", stop_during_the_copy)

    assert main(["check", "--yes"]) == 2

    assert "Stopped after 0 of 16 runs. Cost: USD 0.00." in capsys.readouterr().err
    assert made_folders == [("scripts", whole)]
    assert made.starts() == copies(tmp_path) == []


def test_a_signal_while_hel_asks_a_python_where_modules_load_from(project, tmp_path) -> None:
    """The first action of this Python is to stop HEL."""
    made = project(old=same("1"), new=same("1"))
    made.write("hel.yaml", "agent: python agent.py\ntasks: tasks.jsonl\n")
    made.write(".venv/pyvenv.cfg", "")
    program = '#!/bin/sh\necho $$ >> "$AGENT_LOG"\nkill -TERM $PPID\nsleep 60\n'
    made.write(".venv/bin/python", program)
    (made.root / ".venv" / "bin" / "python").chmod(0o755)

    output, progress = start(made, "--yes", "--json").communicate(timeout=20)

    assert json.loads(output)["reason"] == "Nothing was run."
    assert "Traceback" not in progress
    assert copies(tmp_path) == []
    (pid,) = made.starts()
    wait_until(lambda: is_gone(pid))


def test_runs_end_when_a_result_cannot_be_saved(project, tmp_path, monkeypatch, capsys) -> None:
    """The first agent forbids new files in .hel after the three others have started."""
    agent = (
        CHILD
        + """
while question == "q0" and len(open(os.environ["AGENT_LOG"]).readlines()) < 4:
    time.sleep(0.01)
if question != "q0":
    time.sleep(60)
os.chmod(os.path.join(os.path.dirname(os.environ["AGENT_LOG"]), "project", ".hel"), 0o500)
"""
    )
    made = project(old=same("1"), new=same("1"), agent=agent)

    assert main(["check", "--yes"]) == 2

    (made.root / ".hel").chmod(0o700)
    assert "PermissionError" in capsys.readouterr().err
    assert copies(tmp_path) == []
    assert len(made.starts()) == 4
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


# Logs its own process and a child, and hangs. For q0 it fails when three others hang.
HANGING_SCRIPT = """
import json, os, subprocess, sys, time
child = subprocess.Popen(["sleep", "60"])
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{os.getpid()}\\n{child.pid}\\n")
while sys.argv[1:] or json.load(sys.stdin)["input"] != "q0":
    time.sleep(60)
while len(open(os.environ["AGENT_LOG"]).readlines()) < 8:
    time.sleep(0.01)
sys.exit("the rubric is missing")
"""


@pytest.mark.parametrize(
    ("setting", "sent", "cost"), [("scorer", "INT", "unknown"), ("reset", "TERM", "USD 0.00")]
)
def test_a_scorer_or_a_reset_ends_with_a_stopped_check(
    project, tmp_path, setting, sent, cost
) -> None:
    """The first reset comes before the first agent, so nothing has cost anything yet."""
    agent = """print('{"output": "right"}')"""
    settings = f"{setting}: {sys.executable} -S script.py hang\nparallel: 4\n"
    made = project(old=same("1"), new=same("1"), agent=agent, settings=settings)
    made.write("script.py", HANGING_SCRIPT)
    hel = start(made, "--yes", "--json")
    wait_until(lambda: len(made.starts()) == 8)

    hel.send_signal(signal.Signals[f"SIG{sent}"])
    output, progress = hel.communicate(timeout=PATIENCE_S)

    assert hel.returncode == 2
    assert json.loads(output)["reason"] == f"Stopped after 0 of 16 runs. Cost: {cost}."
    assert "Traceback" not in progress
    assert copies(tmp_path) == []
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


def test_a_failed_scorer_ends_those_of_other_tasks(project, tmp_path, capsys) -> None:
    agent = """print('{"output": "right"}')"""
    settings = f"scorer: {sys.executable} -S script.py\n"
    made = project(old=same("1"), new=same("1"), agent=agent, settings=settings)
    made.write("script.py", HANGING_SCRIPT)

    assert main(["check", "--yes"]) == 2

    message = capsys.readouterr().err
    assert '"q0": exit code 1.' in message
    assert "\nthe rubric is missing\nIt judged a run of the " in message
    assert copies(tmp_path) == []
    assert len(made.starts()) == 8
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


def test_child_processes_end_with_their_run(project, tmp_path) -> None:
    """A run ends with its main process or at the time limit, and its children end with it."""
    agent = CHILD + "if question == 'q0': time.sleep(60)\n"
    made = project(
        old=same("1", tasks=2), new=same("1", tasks=2), agent=agent, settings="timeout_s: 1\n"
    )
    hel = start(made, "--yes", "--json")

    output, progress = hel.communicate(timeout=20)

    # Standard output is one JSON object, although the agent prints noise.
    result = json.loads(output)
    assert "noise" not in output + progress
    assert (result["new"]["timeouts"], result["new"]["correct"]) == (1, 1)
    assert (result["old"]["timeouts"], result["old"]["correct"]) == (1, 1)
    assert len(made.starts()) == 4
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


@pytest.mark.parametrize("gone", [["stdout"], ["stdout", "stderr"]])
def test_a_result_that_nobody_reads_is_no_verdict(project, tmp_path, gone) -> None:
    """The edit is better, but the reader of a pipe has left. Python would end with 1 or 120."""
    made = project(old=same("0"), new=same("1"))
    hel = start(made, "--yes", "--json")
    for name in gone:
        getattr(hel, name).close()

    if "stderr" not in gone:
        assert "could not be written" in hel.stderr.read()

    assert hel.wait(timeout=20) == 2
    assert copies(tmp_path) == []


def test_a_closed_error_output_does_not_break_the_check(project) -> None:
    """Python then has no sys.stderr."""
    made = project(old=same("0"), new=same("1"))
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    command = ["sh", "-c", 'exec "$@" 2>&-', "sh", *HEL, "--yes", "--json"]

    done = subprocess.run(command, cwd=made.root, env=env, stdout=subprocess.PIPE, timeout=30)

    assert json.loads(done.stdout)["verdict"] == "BETTER"
    assert done.returncode == 0


def test_without_a_terminal_hel_prints_the_plan_and_stops(project, tmp_path) -> None:
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))

    output, plan = start(made).communicate(timeout=PATIENCE_S)

    assert output == ""
    assert "Changed files (1): script.json" in plan
    assert "To approve: hel check --yes" in plan
    assert made.starts() == []
    assert copies(tmp_path) == []
    assert not (made.root / ".hel").exists()


# The first 4 tasks end at once. Then four runs hang, and one of them has filled the disk.
FILLING = (
    CHILD
    + """
if question > "q3":
    if question == "q4":
        while len(open(os.environ["AGENT_LOG"]).readlines()) < 8 + 4:
            time.sleep(0.01)
        with open(os.path.join(os.path.dirname(os.environ["AGENT_LOG"]), "free"), "w") as free:
            free.write("1999999999")
    time.sleep(60)
"""
)


def test_a_check_ends_when_the_disk_fills_up_during_a_run(project, tmp_path, capsys) -> None:
    agent = FILLING.replace('"right"', '"right", "cost_usd": 0.1')
    settings = "cost_per_run_usd: 0.02\ncost_limit_usd: 2\n"
    made = project(old=same("1"), new=same("1"), agent=agent, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] is None
    assert result["reason"] == (
        "The disk that holds the copies of the check is nearly full: 1.9 GB is free, and HEL ends "
        "a check below 2.0 GB. Stopped after 8 of 16 runs. Cost: about USD 1.20. Runs without a "
        "cost report (4) count as USD 0.10 each."
    )
    # The runs that HEL ended are neither failed nor saved, and there are no scores.
    assert not {"tasks", "difference", "interval"} & set(result)
    assert not {"runs", "correct", "crashes"} & (set(result["old"]) | set(result["new"]))
    assert len(Path(result["results"]).read_text().splitlines()) == 8
    assert copies(tmp_path) == []
    assert len(made.starts()) == 8 + 4
    for pid in made.starts():
        wait_until(lambda pid=pid: is_gone(pid))


@pytest.mark.parametrize("command", ["add", "checkout-index"])
def test_a_check_ends_when_the_disk_fills_up_while_git_writes(
    project, tmp_path, monkeypatch, capsys, command
) -> None:
    """Git stores every file of a copy again, also on a disk with copy-on-write."""
    made = project(old=same("1"), new=same("1"))
    fill = f'echo $$ >> "$AGENT_LOG"; echo 1999999999 > "{tmp_path}/free"; exec sleep 60'
    monkeypatch.setenv("PATH", made.before_git(command, fill), prepend=os.pathsep)
    began = time.monotonic()

    assert main(["check", "--yes"]) == 2

    assert time.monotonic() - began < 30
    message = capsys.readouterr().err
    assert "HEL ends a check below 2.0 GB. Nothing was run.\n" in message
    assert copies(tmp_path) == []
    (pid,) = made.starts()
    assert is_gone(pid)


# Hangs until the file `go` lies next to the log.
WAITING = """
import json, os, pathlib, time
log = pathlib.Path(os.environ["AGENT_LOG"])
with log.open("a") as file:
    file.write("started\\n")
deadline = time.monotonic() + 30
while not log.with_name("go").exists() and time.monotonic() < deadline:
    time.sleep(0.01)
print(json.dumps({"output": "right"}))
"""


def test_the_next_check_removes_only_what_a_killed_one_left(project, tmp_path) -> None:
    made = project(old=same("1", tasks=2), new=same("1", tasks=2), agent=WAITING)
    cache = tmp_path / "cache" / "hel" / "check"
    killed = start(made, "--yes")
    wait_until(lambda: len(made.starts()) == 2)
    left = {*copies(tmp_path)}
    running = start(made, "--yes", "--json")
    wait_until(lambda: len(made.starts()) == 4)
    own = {*copies(tmp_path)} - left
    # Not from HEL, or from a preview without locks, whose check can still run.
    others = {"notes.txt", "check-notes123", "check-20261224", "tmpab12cd34", "check-ab12cd34"}
    for name in ("notes.txt", "check-notes123"):
        (cache / name).write_text("mine")
    for name in ("check-20261224", "tmpab12cd34"):
        (cache / name / "new").mkdir(parents=True)
        (cache / name / "new" / "notes.txt").write_text("mine")
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "data").write_text("mine")
    (cache / "check-ab12cd34").symlink_to(tmp_path / "shared")
    killed.kill()
    killed.communicate()
    # Its agents go on, because nobody can end them, and HEL must not wait for them.
    assert {*copies(tmp_path)} == left | own | others

    _, plan = start(made).communicate(timeout=20)

    assert "some copies are still in" not in plan
    assert {*copies(tmp_path)} == own | others
    assert (cache / "check-20261224" / "new" / "notes.txt").read_text() == "mine"
    assert (tmp_path / "shared" / "data").read_text() == "mine"
    (tmp_path / "go").touch()
    output, _ = running.communicate(timeout=30)
    assert running.returncode == 3
    assert json.loads(output)["new"]["correct"] == 2
    assert {*copies(tmp_path)} == others


def test_a_check_that_starts_does_not_lose_its_folder_to_another_one(
    project, tmp_path, monkeypatch
) -> None:
    """The other one cleans up when the folder exists and does not have its lock yet."""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1))
    lock = fcntl.flock
    plans = []

    def lock_after_another_check(*args) -> None:
        plans.append(start(made).communicate(timeout=20)[1])
        lock(*args)

    monkeypatch.setattr(fcntl, "flock", lock_after_another_check)

    assert main(["check", "--yes"]) == 3

    (plan,) = plans
    assert "To approve: hel check --yes" in plan
    assert copies(tmp_path) == []
