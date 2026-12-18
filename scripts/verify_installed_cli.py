"""Run the installed HEL commands in an empty directory, without a checkout."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def check(directory: Path, *args: str, expected: int = 0) -> str:
    command = Path(sys.executable).with_name("hel")
    result = subprocess.run(
        [command, *args],
        cwd=directory,
        env={"PATH": os.defpath, "HOME": str(directory), "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != expected:
        raise RuntimeError(f"hel {args} failed: {result.stderr} {result.stdout}")
    return " ".join(result.stdout.split())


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
    print("Installed CLI demo, ticket replay, initialization and smoke evaluation passed.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
