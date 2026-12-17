"""Install a local wheel in a new offline uv environment and verify CLI/SDK parity."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def verify(work: Path) -> None:
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("uv is required with cached build and runtime dependencies")
    dist = work / "dist"
    subprocess.run(
        [uv, "build", "--offline", "--wheel", "--out-dir", str(dist)], cwd=ROOT, check=True
    )
    (wheel,) = dist.glob("*.whl")
    data = "hel/adapters/tau_retail/data/"
    assets = {
        data + file
        for file in (
            "LICENSE",
            "SOURCE.md",
            "orders.json.gz",
            "products.json.gz",
            "tasks_test.json.gz",
            "tasks_train.json.gz",
            "tool_infos.json",
            "users.json.gz",
        )
    }
    assets.add("hel/adapters/harbor/solutions/write_answer.sh")
    with ZipFile(wheel) as archive:
        if not assets.issubset(archive.namelist()):
            raise RuntimeError("Missing benchmark assets or attribution")
        for entry in archive.namelist():
            if not (
                entry in assets
                or entry.startswith("hel/")
                and entry.endswith(".py")
                or entry.split("/")[0].endswith(".dist-info")
            ):
                raise RuntimeError(f"Unexpected wheel member: {entry}")
    venv = work / "env"
    subprocess.run(
        [uv, "venv", "--offline", "--python", sys.executable, str(venv)], cwd=work, check=True
    )
    python = venv / "bin/python"
    subprocess.run(
        [uv, "pip", "install", "--offline", "--python", str(python), str(wheel)],
        cwd=work,
        check=True,
    )
    consumer = work / "consumer"
    fixture = "tests/fixtures/search-agent-v0.1.0"
    for folder in (fixture, "control", "datasets/search-v1"):
        shutil.copytree(ROOT / folder, consumer / folder)
    shutil.copyfile(ROOT / "examples/sdk_offline.py", consumer / "example.py")
    env = dict(
        PATH=str(venv / "bin") + os.pathsep + os.defpath,
        HOME=str(work),
        HEL_ROOT=str(consumer),
        HEL_ARTIFACTS=str(consumer / "artifacts"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    shutil.copyfile(ROOT / "examples/sdk_adapter.py", consumer / "adapter.py")
    subprocess.run(
        [python, "-I", "-B", "adapter.py", "new-project"], cwd=consumer, env=env, check=True
    )
    cli = subprocess.check_output(
        [
            venv / "bin/hel",
            "eval",
            "run",
            "--dataset",
            "search-v1",
            "--split",
            "dev",
            "--harness",
            fixture,
        ],
        cwd=consumer,
        env=env,
        text=True,
    )
    output = subprocess.check_output(
        [python, "-I", "-B", "example.py"], cwd=consumer, env=env, text=True
    )
    sdk = json.loads(output)
    metrics = dict(line.split(": ", 1) for line in cli.splitlines() if ": " in line)
    if any(float(metrics[key]) != value for key, value in sdk["baseline_dev"].items()):
        raise RuntimeError("CLI and SDK disagree")
    report = consumer / "artifacts/sdk-example/report.json"
    if not sdk["replay_passed"] or sdk["delta_pp"] <= 0 or not report.is_file():
        raise RuntimeError("Expected replay, positive selection delta and paired report")
    print(json.dumps(sdk, indent=2))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(Path(directory))
