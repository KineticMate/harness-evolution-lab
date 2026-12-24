"""docs/check.md and the example project: the page is what these tests run."""

from __future__ import annotations

import os
import pty
import re
import subprocess
import sys
from pathlib import Path

from hel.check.command import EXIT_CODES
from hel.check.settings import Settings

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
    names = ("NAME", "EMAIL")
    identity = {f"GIT_{who}_{name}": "t" for who in ("AUTHOR", "COMMITTER") for name in names}
    # The page copies the example into the home folder.
    env = os.environ | identity | {"HOME": str(tmp_path), "PATH": os.pathsep.join(path)}
    env |= {"XDG_CACHE_HOME": str(tmp_path / "cache"), "AGENT_LOG": str(tmp_path / "agent.log")}
    user, terminal = pty.openpty()
    os.write(user, b"y\n")
    try:
        done = subprocess.run(
            ["bash", "-e", "-c", "\n".join(commands)],
            cwd=REPO,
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
