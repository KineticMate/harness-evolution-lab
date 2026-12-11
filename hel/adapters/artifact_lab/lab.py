"""Client for an external artifact lab: a directory with tasks, recorded builds and a CLI.

HEL never imports the lab. It reads files under the lab root and calls the lab's own
command-line tool, so the lab keeps its code, its tasks and its scorer; HEL only needs
this contract:

* ``<lab>/tasks/<task>/task.json`` with ``id``, ``product`` and ``picture`` (a file in
  the same directory: the target the build must reproduce).
* ``<lab>/results/<name>/`` for a recorded build: ``run.json`` (``task``),
  ``source/`` (one ``<side>.svg`` per side, plus the files they reference) and,
  optionally, ``agents.json`` and ``spend.json`` (lists of rows with ``usd``).
* ``<cli> prepare --task DIR --run DIR --cap 0`` makes a run directory and prints JSON
  with a ``sides`` mapping.
* ``<cli> check RUN/<side>.svg --tag TAG`` prints JSON with ``similarity`` (``ssim``,
  ``mean_difference``), ``texts_ok``, ``texts_to_fix``,
  ``picture_texts_without_svg_text``, ``gates_pass`` and ``gates_failed`` (rows with
  ``gate``).

The lab root comes from ``HEL_ARTIFACT_LAB``. Both commands must be local and free;
the adapter passes a spend cap of 0 to ``prepare`` and calls no other command.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

LAB_ENV = "HEL_ARTIFACT_LAB"
# Names ``prepare`` creates in a run directory. A build may not replace them: the
# picture and the run file are what the check compares against.
RESERVED = ("picture", "review", "run.json", "inventory-seed.json")
TIMEOUT_S = 300


class LabError(RuntimeError):
    pass


def lab_root() -> Path:
    value = os.environ.get(LAB_ENV)
    if not value:
        raise LabError(f"{LAB_ENV} is not set; it must name the lab directory")
    root = Path(value).resolve()
    if not (root / "tasks").is_dir():
        raise LabError(f"{root} is not a lab: it has no tasks/ directory")
    return root


def inside(root: Path, rel: str) -> Path:
    """``root / rel``, refused when it leaves ``root`` (a harness names lab paths)."""
    path = (root / rel).resolve()
    if root != path and root not in path.parents:
        raise LabError(f"path leaves the lab: {rel}")
    return path


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise LabError(f"cannot read {path}: {exc}") from exc


def task_sha(lab: Path, task_dir: str) -> str:
    """Identity of a task: its task file and its picture, byte for byte."""
    directory = inside(lab, task_dir)
    task = read_json(directory / "task.json")
    digest = hashlib.sha256((directory / "task.json").read_bytes())
    digest.update((directory / str(task["picture"])).read_bytes())
    return digest.hexdigest()


def _cli(lab: Path, cli: str, *args: str, cwd: Path | None = None) -> dict[str, Any]:
    command = inside(lab, cli)
    try:
        done = subprocess.run(
            [str(command), *args], capture_output=True, text=True, cwd=cwd, timeout=TIMEOUT_S
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LabError(f"{cli} {args[0]}: {exc}") from exc
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip()[-300:]
        raise LabError(f"{cli} {args[0]} failed: {tail}")
    try:
        data = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise LabError(f"{cli} {args[0]} did not print JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LabError(f"{cli} {args[0]} printed {type(data).__name__}, expected an object")
    return data


def sides_of(lab: Path, cli: str, task_dir: str) -> list[str]:
    """The sides a task's product has, as the lab's ``prepare`` reports them."""
    with tempfile.TemporaryDirectory() as tmp:
        prepared = _cli(
            lab, cli, "prepare", "--task", str(inside(lab, task_dir)),
            "--run", str(Path(tmp) / "run"), "--cap", "0",
        )  # fmt: skip
    return list(prepared["sides"])


def measure(
    lab: Path, cli: str, task_dir: str, source: str, sides: list[str]
) -> dict[str, dict[str, Any]]:
    """Run the lab's check on every side of a build. Nothing is left in the lab.

    The build is copied into a fresh run directory that ``prepare`` made from the task,
    so the check always compares against the task's own picture.
    """
    build = inside(lab, source)
    if not build.is_dir():
        raise LabError(f"build directory missing: {source}")
    measured: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        run = Path(tmp) / "run"
        _cli(lab, cli, "prepare", "--task", str(inside(lab, task_dir)), "--run", str(run),
             "--cap", "0")  # fmt: skip
        for entry in sorted(build.iterdir()):
            if entry.name in RESERVED or entry.is_symlink():
                continue
            if entry.is_dir():
                shutil.copytree(entry, run / entry.name, symlinks=True, dirs_exist_ok=True)
            else:
                shutil.copy2(entry, run / entry.name)
        for side in sides:
            svg = run / f"{side}.svg"
            if not svg.is_file():
                measured[side] = {"delivered": False}
                continue
            checked = _cli(lab, cli, "check", str(svg), "--tag", "hel", cwd=run)
            to_fix = len(checked["texts_to_fix"])
            measured[side] = {
                "delivered": True,
                "gates_pass": bool(checked["gates_pass"]),
                "gates_failed": sorted(str(g.get("gate")) for g in checked["gates_failed"]),
                "texts": int(checked["texts_ok"]) + to_fix,
                "texts_ok": int(checked["texts_ok"]),
                "picture_texts_missing": len(checked["picture_texts_without_svg_text"]),
                "ssim": float(checked["similarity"]["ssim"]),
                "mean_difference": float(checked["similarity"]["mean_difference"]),
            }
    return measured


def recorded_build(lab: Path, result: str, task_dir: str, sides: list[str]) -> dict[str, Any]:
    """A build that already exists in ``results/``: its files and what it cost."""
    directory = inside(lab, f"results/{result}")
    run = read_json(directory / "run.json")
    if run.get("task") != Path(task_dir).name:
        raise LabError(f"result {result} is a build of {run.get('task')!r}, not of this task")
    source = directory / "source"
    if not source.is_dir():
        raise LabError(f"result {result} has no source/ directory")

    def rows(name: str) -> list[dict[str, Any]]:
        path = directory / name
        data = read_json(path) if path.is_file() else []
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    agents: list[dict[str, Any]] = [
        {
            "role": str(a.get("role")),
            "model": str(a.get("model")),
            "usd": float(a.get("usd", 0.0)),
            "replies": int(a.get("replies", 0)),
            "minutes": float(a.get("minutes", 0.0)),
        }
        for a in rows("agents.json")
    ]
    files = {
        side: hashlib.sha256((source / f"{side}.svg").read_bytes()).hexdigest()
        if (source / f"{side}.svg").is_file()
        else None
        for side in sides
    }
    return {
        "kind": "recorded",
        "result": result,
        "source": f"results/{result}/source",
        "files": files,
        "agents": agents,
        "usd": {
            "agents": round(sum(a["usd"] for a in agents), 6),
            "assets": round(sum(float(r.get("usd", 0.0)) for r in rows("spend.json")), 6),
        },
        "minutes": round(sum(a["minutes"] for a in agents), 3),
        "replies": sum(a["replies"] for a in agents),
    }
