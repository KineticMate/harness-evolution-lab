"""Run the installed HEL commands in an empty directory, without a checkout."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def check(directory: Path, *args: str, expected: int = 0, home: Path | None = None) -> str:
    command = Path(sys.executable).with_name("hel")
    result = subprocess.run(
        [command, *args],
        cwd=directory,
        env={"PATH": os.defpath, "HOME": str(home or directory), "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != expected:
        raise RuntimeError(f"hel {args} failed: {result.stderr} {result.stdout}")
    return " ".join(result.stdout.split())


def verify_check(directory: Path) -> None:
    """Judge an edit of the example agent. The example comes from the checkout, HEL does not."""
    project = directory / "agent"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "check", project)
    commit = ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "Old"]
    for args in (["init", "-q"], ["add", "-A"], commit):
        subprocess.run(["git", *args], cwd=project, check=True, timeout=60)
    with (project / "rules.txt").open("a") as rules:
        rules.write("broken missing wrong -> send a new one\n")
        rules.write("delivered arrived -> track the parcel\n")
        rules.write("moved -> change the address\n")
        rules.write("receipt -> send the invoice\n")
        rules.write("locked -> reset the password\n")
    report = check(project, "check", "--yes", home=directory)
    if not report.startswith("BETTER"):
        raise RuntimeError(report)


def verify(directory: Path) -> None:
    report = check(directory, "demo")
    if "Selected G2" not in report or "Release NO_CHANGE" not in report:
        raise RuntimeError(report)
    faults = check(directory, "demo", "tickets")
    if not all(token in faults for token in ("HTTP 202", "REJECTED", "HTTP 504", "ESCALATED")):
        raise RuntimeError(faults)
    if any(directory.iterdir()):
        raise RuntimeError("Demo left files behind")
    lab = directory / "new lab"
    check(directory, "init", lab.name)
    check(lab, "init", expected=2)
    check(lab, "eval", "smoke")
    verify_check(directory)
    print(
        "Installed CLI demo, ticket replay, initialization, smoke evaluation and hel check passed."
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
