"""Pinned, local execution for one benign Harbor-format file task.

This module intentionally does not launch Docker, Harbor or an arbitrary agent.
It imports an upstream task directory as evidence, then runs only two reviewed
local solution implementations. The verifier is a separate Python process with a
sanitized environment and OS resource limits. It is an offline conformance bridge,
not an OS sandbox for untrusted arbitrary code.
"""

from __future__ import annotations

import json
import platform
import resource
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from hel.core.util import sha256_file, sha256_text

PACK_NAME = "harbor-hello-hitch-v0.2.19"
TASK_ID = "hello-hitch"
UPSTREAM_COMMIT = "4c884898e880655312858e8be1d67b091ac8a52b"
SOURCE_DIGEST = "a140852a8944388e70e3641fca9b405046622c2ad6a554f987587cfc0e3ad8a7"
MAX_TASK_BYTES = 64 * 1024
MAX_ARTIFACT_BYTES = 4 * 1024
WALL_TIMEOUT_SECONDS = 2.0
MEMORY_BYTES = 64 * 1024 * 1024

_DIGESTS = {
    "hello-hitch/task.toml": ("ae9a306224daa47ee039710a0378a66d20e98e6d0a09ee094f62994f2d4f70c1"),
    "hello-hitch/instruction.md": (
        "f15376323fd3b423ddbcdb92259a9dfe3de9d8bc9f5020104de63a4feaccfe71"
    ),
    "hello-hitch/environment/Dockerfile": (
        "1379e9d13185f5baddfafa89d7458faf7c19410b1d5a0253f2602f1020bd0199"
    ),
    "hello-hitch/tests/test.sh": (
        "2881f83c22affc5f1b9b3b16090912db8d66d0e34aeebebde91209f9133665aa"
    ),
}

_VERIFIER = """import hashlib, json, pathlib, sys
p = pathlib.Path(sys.argv[1]) / 'answer.txt'
expected = b'Hello, Hitch!\\n'
actual = p.read_bytes() if p.is_file() else b''
print(json.dumps({'raw_score': int(actual == expected),
                  'answer_sha256': hashlib.sha256(actual).hexdigest() if actual else None,
                  'answer_bytes': len(actual)}))
"""


class HarborPackError(ValueError):
    pass


class HarborVerifierError(HarborPackError):
    pass


@dataclass(frozen=True)
class HarborTask:
    task_id: str
    instruction: str
    agent_timeout_sec: int
    verifier_timeout_sec: int
    source_files: dict[str, str]


@dataclass(frozen=True)
class HarborPack:
    root: Path
    source_commit: str
    task: HarborTask


@dataclass(frozen=True)
class HarborRun:
    task_id: str
    runtime: Literal["python", "shell"]
    raw_score: float
    passed: bool
    elapsed_ms: float
    artifact_sha256: str | None
    artifact_bytes: int
    verifier_sha256: str
    source_commit: str
    exit_code: int
    stderr: str
    execution_status: Literal["completed", "timeout", "launch_error"]
    verifier_status: Literal["completed", "error"]
    verifier_error: str | None
    resource_limits: dict[str, str]


def fixture_root() -> Path:
    # This pinned fixture is package source, not a mutable HEL_ROOT dataset.
    return Path(__file__).resolve().parents[3] / "tests" / "fixtures" / PACK_NAME


def _validate_tree(root: Path) -> None:
    total = 0
    for relative, expected in _DIGESTS.items():
        path = root / relative
        if not path.is_file() or path.is_symlink():
            raise HarborPackError(f"missing or unsafe source file: {relative}")
        total += path.stat().st_size
        if sha256_file(path) != expected:
            raise HarborPackError(f"source digest mismatch: {relative}")
    if total > MAX_TASK_BYTES:
        raise HarborPackError(f"task pack exceeds {MAX_TASK_BYTES} bytes")
    source = root / "SOURCE.md"
    if not source.is_file() or source.is_symlink():
        raise HarborPackError("SOURCE.md is required for provenance")
    if sha256_file(source) != SOURCE_DIGEST:
        raise HarborPackError("provenance digest mismatch: SOURCE.md")


def load_hello_hitch_pack(root: Path | None = None) -> HarborPack:
    """Load exactly the pinned upstream example and reject local drift."""
    root = (root or fixture_root()).resolve()
    _validate_tree(root)
    raw = tomllib.loads((root / TASK_ID / "task.toml").read_text(encoding="utf-8"))
    agent = raw.get("agent")
    verifier = raw.get("verifier")
    if not isinstance(agent, dict) or not isinstance(verifier, dict):
        raise HarborPackError("task.toml needs agent and verifier sections")
    instruction = (root / TASK_ID / "instruction.md").read_text(encoding="utf-8")
    if "answer.txt" not in instruction or "Hello, Hitch!" not in instruction:
        raise HarborPackError("unexpected task instruction")
    return HarborPack(
        root=root,
        source_commit=UPSTREAM_COMMIT,
        task=HarborTask(
            task_id=TASK_ID,
            instruction=instruction,
            agent_timeout_sec=int(agent["timeout_sec"]),
            verifier_timeout_sec=int(verifier["timeout_sec"]),
            source_files={key: value for key, value in _DIGESTS.items()},
        ),
    )


_LIMITS = (
    ("cpu", resource.RLIMIT_CPU, 1),
    ("address_space", resource.RLIMIT_AS, MEMORY_BYTES),
    ("file_size", resource.RLIMIT_FSIZE, MAX_ARTIFACT_BYTES),
    ("open_files", resource.RLIMIT_NOFILE, 16),
)


def _limit_capabilities() -> dict[str, str]:
    """Report limits which this host can attempt without hiding unsupported ones."""
    result: dict[str, str] = {}
    for name, kind, requested in _LIMITS:
        if name == "address_space" and platform.system() == "Darwin":
            result[name] = "unsupported: macOS child RLIMIT_AS"
            continue
        try:
            _, hard = resource.getrlimit(kind)
        except (OSError, ValueError):
            result[name] = "unsupported: unavailable"
            continue
        if hard != resource.RLIM_INFINITY and hard < requested:
            result[name] = f"unsupported: host hard limit {hard}"
            continue
        result[name] = "enforced"
    return result


def _limits(capabilities: dict[str, str]) -> None:
    for name, kind, requested in _LIMITS:
        if capabilities[name] != "enforced":
            continue
        resource.setrlimit(kind, (requested, requested))


def _safe_env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C", "NO_PROXY": "*"}


def _solution_command(runtime: Literal["python", "shell"]) -> list[str]:
    root = Path(__file__).with_name("solutions")
    if runtime == "python":
        return [sys.executable, "-I", str(root / "write_answer.py")]
    if runtime == "shell":
        return ["/bin/sh", str(root / "write_answer.sh")]
    raise HarborPackError(f"unsupported trusted runtime: {runtime}")


def _score(app: Path, home: Path, capabilities: dict[str, str]) -> tuple[float, str | None, int]:
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-c", _VERIFIER, str(app)],
            cwd=app,
            env=_safe_env(home),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=WALL_TIMEOUT_SECONDS,
            check=False,
            preexec_fn=lambda: _limits(capabilities),
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise HarborVerifierError("verifier timeout") from exc
    if completed.returncode != 0:
        raise HarborVerifierError(
            f"verifier exit {completed.returncode}: {completed.stderr.strip()}"
        )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise HarborVerifierError("verifier returned invalid JSON") from exc
    size = int(payload["answer_bytes"])
    if size > MAX_ARTIFACT_BYTES:
        raise HarborPackError("verifier observed an oversized artifact")
    return float(payload["raw_score"]), payload["answer_sha256"], size


def run_trusted_solution(
    pack: HarborPack, task_id: str, runtime: Literal["python", "shell"]
) -> HarborRun:
    """Run one reviewed local solution in a disposable, offline-oriented workspace."""
    if task_id != pack.task.task_id:
        raise HarborPackError(f"unknown task {task_id!r}")
    started = time.monotonic()
    capabilities = _limit_capabilities()
    with tempfile.TemporaryDirectory(prefix="hel-harbor-") as temporary:
        root = Path(temporary)
        app, home = root / "app", root / "home"
        app.mkdir()
        home.mkdir()
        execution_status: Literal["completed", "timeout", "launch_error"]
        try:
            completed = subprocess.run(
                _solution_command(runtime),
                cwd=app,
                env=_safe_env(home),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=min(WALL_TIMEOUT_SECONDS, float(pack.task.agent_timeout_sec)),
                check=False,
                preexec_fn=lambda: _limits(capabilities),
                start_new_session=True,
            )
            exit_code, stderr, execution_status = (
                completed.returncode,
                completed.stderr,
                "completed",
            )
        except subprocess.TimeoutExpired as exc:
            exit_code, stderr, execution_status = -1, str(exc), "timeout"
        except OSError as exc:
            exit_code, stderr, execution_status = -1, str(exc), "launch_error"
        verifier_status: Literal["completed", "error"]
        try:
            score, digest, size = _score(app, home, capabilities)
            verifier_status, verifier_error = "completed", None
        except HarborVerifierError as exc:
            score, digest, size = 0.0, None, 0
            verifier_status, verifier_error = "error", str(exc)
        return HarborRun(
            task_id=task_id,
            runtime=runtime,
            raw_score=score,
            passed=score == 1.0 and exit_code == 0 and verifier_status == "completed",
            elapsed_ms=round((time.monotonic() - started) * 1000, 3),
            artifact_sha256=digest,
            artifact_bytes=size,
            verifier_sha256=sha256_text(_VERIFIER),
            source_commit=pack.source_commit,
            exit_code=exit_code,
            stderr=stderr[-1000:],
            execution_status=execution_status,
            verifier_status=verifier_status,
            verifier_error=verifier_error,
            resource_limits=capabilities,
        )
