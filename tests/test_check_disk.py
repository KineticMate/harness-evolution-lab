"""A check copies a project quickly, never fills the disk and removes what a killed one left."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import sys
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest
from check_project import Terminal, same

import hel.check.disk as disk_module
from hel.cli import main

GB = 10**9
MB = 10**6


# Writes down what a run finds, except in .git: the mode, time, links and flags of everything.
LOOK = """
import json, os, pathlib
found = {}
for folder, names, files in os.walk("."):
    names[:] = [name for name in names if name != ".git"]
    for name in (*names, *files):
        path = os.path.join(folder, name)
        seen = os.lstat(path)
        text = os.readlink(path) if os.path.islink(path) else (
            pathlib.Path(path).read_text() if name in files else "")
        found[path[2:]] = [
            seen.st_mode, seen.st_mtime_ns, seen.st_nlink if name in files else 0,
            getattr(seen, "st_flags", 0), text.replace(os.getcwd(), "HERE")]
"""


def share_data(target, request, source) -> None:
    """The call with which Linux makes a copy-on-write copy of one file."""
    assert request == 0x40049409
    os.write(target.fileno(), os.pread(source, os.fstat(source).st_size, 0))


@pytest.fixture()
def disk(request, monkeypatch) -> str:
    """What the disk can do. Without a parameter it makes ordinary copies only."""
    kind = getattr(request, "param", "ordinary")
    if kind == "ordinary":
        monkeypatch.setattr(disk_module, "_clone", lambda source, target: False)
    if kind in ("Linux", "Linux, next to the disk of the project"):
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(fcntl, "ioctl", share_data)
    if kind == "Linux, next to the disk of the project":
        clone = disk_module._clone
        monkeypatch.setattr(
            disk_module, "_clone", lambda old, new: "/project/" not in old and clone(old, new)
        )
    return kind


@pytest.mark.parametrize("disk", ["Linux"], indirect=True)
def test_hel_stops_before_it_asks_when_little_space_is_free(
    project, tmp_path, monkeypatch, capsys, disk
) -> None:
    made = project(old=same("1"), new=same("1"))
    monkeypatch.setattr("sys.stdin", Terminal("y\n"))
    (tmp_path / "free").write_text(str(5 * GB - 1))

    assert main(["check"]) == 2

    message = capsys.readouterr().err
    cache = tmp_path / "cache" / "hel" / "check"
    assert f"{cache} has 4.9 GB free, and HEL needs at least 5.0 GB there" in message
    assert "[y/N]" not in message
    assert made.starts() == os.listdir(cache) == []


@pytest.mark.parametrize(
    ("disk", "free"), [("Linux", 5 * GB - 1), ("ordinary", 5 * GB + 1)], indirect=["disk"]
)
def test_hel_looks_at_the_free_space_again_before_it_asks(
    project, tmp_path, monkeypatch, capsys, disk, free
) -> None:
    """Git stores every file of the prepared copies once more. Ordinary copies must also leave room
    for the folders of two runs."""
    made = project(old=same("1"), new=same("1"))
    fill = f'echo {free} > "{tmp_path}/free"'
    monkeypatch.setenv("PATH", made.before_git("add", fill), prepend=os.pathsep)
    monkeypatch.setattr("sys.stdin", Terminal("y\n"))

    assert main(["check"]) == 2

    message = capsys.readouterr().err
    assert "No verdict. Too little space for the copies of a check: " in message
    assert ("0.1 GB for 2 copies of the project" in message) is (disk == "ordinary")
    assert message.endswith("Nothing was run.\n")
    assert "[y/N]" not in message
    assert made.starts() == []


@pytest.mark.parametrize("disk", ["ordinary", "of this computer", "Linux"], indirect=True)
def test_a_run_finds_the_files_of_the_project_as_they_are(project, monkeypatch, disk) -> None:
    """Also with copy-on-write, which has rules of its own for modes and for times of folders."""
    log = 'open(os.environ["AGENT_LOG"], "a").write(json.dumps(found) + "\\n")\n'
    agent = LOOK + log + """print('{"output": "right"}')"""
    made = project(old=same("1", tasks=1), new=same("1", tasks=1), agent=agent)
    made.write(".gitignore", ".env\nlib\n")
    made.write("a/b/text.txt", "text")
    made.write("bin/tool", "#!/bin/sh")
    made.write("lib/package.py", "installed")
    made.write(".env", f"DATA={made.root}/data")
    (made.root / "empty").mkdir()
    (made.root / "link").symlink_to("a/b")
    (made.root / "dangling").symlink_to("nowhere")
    os.link(made.root / "a/b/text.txt", made.root / "same.txt")
    for name, mode in (("a/b/text.txt", 0o440), ("bin/tool", 0o4755), ("lib", 0o500)):
        (made.root / name).chmod(mode)
    if sys.platform == "darwin":
        os.chflags(made.root / "lib/package.py", stat.UF_HIDDEN)
    for number, name in enumerate(("a/b/text.txt", "lib/package.py", "a/b", "a", "lib", "empty")):
        os.utime(made.root / name, ns=(1, 10**18 + number))
    expected: dict = {}
    exec(LOOK, expected)
    copied = []
    copy2 = shutil.copy2
    monkeypatch.setattr(shutil, "copy2", lambda *a, **k: copied.append(a) or copy2(*a, **k))

    assert main(["check", "--yes"]) == 3

    if disk != "of this computer":
        # With copy-on-write no file is written a second time, also not for the prepared copies.
        assert bool(copied) is (disk == "ordinary")
    expected = json.loads(json.dumps(expected["found"]))
    del expected["tasks.jsonl"]
    expected["same.txt"][2] = expected["a/b/text.txt"][2] = 1  # Each name gets a file of its own.
    new = next(run for run in map(json.loads, made.starts()) if '"new"' in run["script.json"][4])
    # HEL writes this one with other paths, and makes links again.
    for name in (".env", "link", "dangling"):
        expected[name][1] = new[name][1]
    assert new == expected


def test_ordinary_copies_stop_when_other_programs_fill_the_disk(
    project, tmp_path, monkeypatch, capsys, disk
) -> None:
    """Such as a second check that started at the same moment and found the same free space."""
    made = project(old=same("1"), new=same("1"))
    for number in range(20):
        made.write(f"data/{number}", "x")
    copied = []
    copy2 = shutil.copy2

    def copy_next_to_others(*args, **options):
        copied.append(args)
        if len(copied) == 5:
            (tmp_path / "free").write_text(str(2 * GB - 1))
        return copy2(*args, **options)

    monkeypatch.setattr(shutil, "copy2", copy_next_to_others)

    assert main(["check", "--yes"]) == 2

    assert "HEL ends a check below 2.0 GB. Nothing was run.\n" in capsys.readouterr().err
    assert len(copied) == 5
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []


@pytest.mark.parametrize("disk", ["Linux, next to the disk of the project"], indirect=True)
@pytest.mark.parametrize("room", [MB // 2, 2 * MB])
def test_a_project_on_another_disk_needs_room_for_one_copy(
    project, tmp_path, capsys, disk, room
) -> None:
    """Inside the folder of HEL all other copies share the data of the first one. A file takes a
    whole block of the disk, so these take 1 MB."""
    made = project(old=same("1"), new=same("1"))
    for number in range(250):
        made.write(f"data/{number}", "x")
    made.write(".hel/old.jsonl", "x" * 3 * MB)  # HEL does not copy this.
    (tmp_path / "free").write_text(str(5 * GB + room))

    assert main(["check", "--json"]) == 2

    output = capsys.readouterr()
    result = json.loads(output.out)
    if room < MB:
        assert "there: 0.1 GB for one copy of the project, and 5.0 GB that" in result["reason"]
    else:
        assert "Copies: copy-on-write, so they need almost no space\n" in output.err
        assert (result["copy_on_write"], result["parallel"]) == (True, 4)


def test_ordinary_copies_need_room_for_four(project, tmp_path, capsys, disk) -> None:
    """Two prepared copies and the folders of two runs. The parts in the message add up."""
    made = project(old=same("1"), new=same("1"))
    with (made.root / "data").open("wb") as data:
        data.truncate(40 * MB)
    (tmp_path / "free").write_text(str(5 * GB + 160 * MB))  # The other files need a bit more.

    assert main(["check"]) == 2

    needed = (
        "has 5.1 GB free, and HEL needs at least 5.2 GB there: 0.2 GB for 4 copies of the project, "
        "and 5.0 GB that stay free for everything else."
    )
    assert needed in capsys.readouterr().err


def used(folder: Path) -> int:
    size = 0
    for parent, _, files in os.walk(folder):
        for name in files:
            with suppress(FileNotFoundError):  # HEL deletes folders at the same time.
                size += os.lstat(os.path.join(parent, name)).st_size
    return size


SCORER = """scorer: echo '{"pass":true}'\n"""


@pytest.mark.parametrize(
    ("settings", "deleted", "capacity", "at_once"),
    [
        # Two prepared copies stay for the whole check.
        pytest.param("", True, 4, 3, id="only the old version is large"),
        pytest.param(SCORER, False, 7, 2, id="two folders for each run"),
    ],
)
def test_ordinary_copies_get_as_many_tasks_at_a_time_as_fit(
    project, tmp_path, monkeypatch, capsys, disk, settings, deleted, capacity, at_once
) -> None:
    """The disk holds 5 GB more than this number of copies of the project, and a bit."""
    cache = tmp_path / "cache" / "hel" / "check"
    # Each agent writes down how many folders there are for the runs in progress.
    agent = """
import json, os, pathlib, time
folders = pathlib.Path.cwd().parents[2]
time.sleep(0.1)
with open(os.environ["AGENT_LOG"], "a") as log:
    log.write(f"{len(list(folders.glob('*/*/project/agent.py')))}\\n")
print(json.dumps({"output": "right"}))
"""
    made = project(old=same("1", 3), new=same("1", 3), agent=agent, settings=settings)
    made.write("zeros", "0" * 2 * MB)
    made.git("add", "zeros")
    made.git("commit", "-q", "-m", "zeros")
    if deleted:
        (made.root / "zeros").unlink()
    full = 5 * GB + int((capacity + 0.4) * 2 * MB)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=full - used(cache)))
    # One case runs. In the others the plan is enough.
    runs = bool(settings)

    assert main(["check", "--json", *(["--yes"] if runs else [])]) == (3 if runs else 2)

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert (result["copy_on_write"], result["parallel"]) == (False, at_once)
    count = 2 + (2 if settings else 1) * at_once
    copies = f"Copies: ordinary ones of 0.1 GB each, at most {count} at the same time"
    assert copies in output.err
    assert f"at most {at_once} tasks at a time" in output.err
    lowered = f"Warning: `parallel` is {at_once} in this check and not 4, because"
    assert lowered in output.err
    assert len(made.starts()) == (6 if runs else 0)
    assert max(map(int, made.starts()), default=0) <= 2 * at_once
