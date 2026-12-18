"""Install a local wheel in a new offline uv environment and verify CLI/SDK parity."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def bundled_assets(includes: dict[str, str]) -> set[str]:
    # Only the public lab files declared in the wheel build belong under hel/_lab.
    patterns = {
        "control": ("release_gate.yaml",),
        "docs/research/p23/evolution": (
            "dev.json",
            "index.json",
            "release.json",
            "runs.json",
            "selection.json",
            "summary.json",
        ),
        "docs/research/p23/handoff": ("false_ack.json", "lost_ack.json"),
        "datasets": ("*/MANIFEST.json", "*/catalog.json", "*/dev.jsonl", "*/selection.jsonl"),
    }
    harness = ("*/harness.yaml", "*/policies/*.yaml", "*/prompts/*.yaml", "*/prompts/*.md")
    assets = set()
    for source, target in includes.items():
        folder = ROOT / source
        globs = patterns.get(source, harness)
        if source.startswith("tests/fixtures/"):
            globs = tuple(pattern.removeprefix("*/") for pattern in harness)
        for pattern in globs:
            assets.update(
                f"{target}/{p.relative_to(folder).as_posix()}" for p in folder.glob(pattern)
            )
    return assets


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
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    includes = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assets.update(bundled_assets(includes))
    authors = ", ".join(author["name"] for author in config["project"]["authors"])
    with ZipFile(wheel) as archive:
        (metadata,) = [p for p in archive.namelist() if p.endswith(".dist-info/METADATA")]
        headers = BytesParser().parsebytes(archive.read(metadata), headersonly=True)
        if not authors or headers["Author"] != authors:
            raise RuntimeError("Missing or incorrect project author")
        for name in ("LICENSE", "NOTICE"):
            path = f"{metadata.removesuffix('METADATA')}licenses/{name}"
            if archive.read(path) != (ROOT / name).read_bytes():
                raise RuntimeError(f"Incorrect wheel attribution: {name}")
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
    # Run outside the repository before seeding any lab data.
    subprocess.run([python, "-I", str(ROOT / "scripts/verify_installed_cli.py")], check=True)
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
