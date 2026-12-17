"""Fail-closed local Docker plumbing for a trusted P9 reference verifier.

ToolRunner accepts only a trusted verifier over inert reference JSON. The
separate P9.3 trial reuses the bounded Docker transport with fixed source pins.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from hel.control.tool_sandbox import (
    PaymentReconciliationInput,
    SandboxLimits,
    ToolPatch,
    ToolSandboxError,
    payment_reconciliation_vectors,
    reconcile_payment,
    validate_tool_patch,
)
from hel.core.util import canonical_json, sha256_text


class ToolRunnerError(RuntimeError):
    """The trusted verifier failed after admission."""


class ToolRunnerRefused(ToolRunnerError):
    """A required safety precondition failed before starting the runtime."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TrustedVerifier(_Frozen):
    """Reviewed control-plane configuration, never supplied by a candidate patch."""

    image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    command: tuple[str, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def _no_shell_or_host_path(self) -> TrustedVerifier:
        if any("/" in part or "\\" in part for part in self.command):
            raise ValueError("trusted verifier command must not contain host paths")
        if self.command[0] in {"sh", "bash", "zsh", "python", "python3"}:
            raise ValueError("trusted verifier command cannot be a shell or interpreter")
        return self


class RunnerPolicy(_Frozen):
    """Separate deny-by-default image allowlists for tool and verifier images."""

    trusted_tool_image_digests: frozenset[str] = Field(default_factory=frozenset)
    trusted_verifier_image_digests: frozenset[str] = Field(default_factory=frozenset)
    verifier: TrustedVerifier


class VerifierCase(_Frozen):
    input: PaymentReconciliationInput
    expected: dict[str, int | str | None]


class VerifierReceipt(_Frozen):
    patch_sha256: str
    verifier_image_digest: str
    command: tuple[str, ...]
    cases_sha256: str
    stdout_sha256: str
    stderr_sha256: str
    exit_reason: str
    exit_code: int
    output_bytes: int
    limits: SandboxLimits
    rollback_target_sha256: str
    candidate_applied: bool = False


@dataclass(frozen=True)
class RuntimeResult:
    exit_code: int
    stdout: bytes
    stderr: bytes
    exit_reason: str


class ContainerRuntime(Protocol):
    def supports_required_isolation(self) -> tuple[bool, str]: ...

    def local_image_digest(self, image_digest: str) -> str | None: ...

    def run_verifier(
        self,
        verifier: TrustedVerifier,
        inputs_dir: Path,
        limits: SandboxLimits,
        container_name: str,
    ) -> RuntimeResult: ...

    def cancel(self, container_name: str) -> None: ...


class DockerRuntime:
    """Local Docker CLI adapter; it has no pull, login, build, or daemon-start path."""

    def __init__(self, docker_bin: str | None = None) -> None:
        self._docker = docker_bin or shutil.which("docker")

    @staticmethod
    def _environment() -> dict[str, str]:
        # Pin every command, including teardown, to the same local daemon.
        return {"PATH": os.environ.get("PATH", ""), "DOCKER_HOST": "unix:///var/run/docker.sock"}

    def supports_required_isolation(self) -> tuple[bool, str]:
        if self._docker is None or os.name == "nt":
            return False, "local Docker CLI is unavailable or unsupported"
        try:
            info = subprocess.run(
                [self._docker, "info", "--format", "{{json .}}"],
                check=True,
                capture_output=True,
                timeout=3,
                env=self._environment(),
            )
            state = json.loads(info.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return False, "local Docker daemon information unavailable"
        if not isinstance(state, dict) or state.get("OSType") != "linux":
            return False, "Linux containers required"
        options = state.get("SecurityOptions")
        if not isinstance(options, list) or "name=seccomp,profile=builtin" not in options:
            return False, "builtin seccomp required"
        controls = ("MemoryLimit", "SwapLimit", "PidsLimit", "CpuCfsPeriod", "CpuCfsQuota")
        if state.get("CgroupVersion") != "2" or any(state.get(k) is not True for k in controls):
            return False, "cgroup v2 resource controls unavailable"
        return True, "local Linux daemon reported builtin seccomp and cgroup v2 controls"

    def local_image_digest(self, image_digest: str) -> str | None:
        if self._docker is None:
            return None
        inspected = subprocess.run(
            [self._docker, "image", "inspect", "--format", "{{.Id}}", image_digest],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
            env=self._environment(),
        )
        found = inspected.stdout.strip()
        return found if inspected.returncode == 0 and found.startswith("sha256:") else None

    def run_verifier(
        self,
        verifier: TrustedVerifier,
        inputs_dir: Path,
        limits: SandboxLimits,
        container_name: str,
    ) -> RuntimeResult:
        return self._run_container(
            verifier.image_digest, verifier.command, inputs_dir, limits, container_name
        )

    def _run_container(
        self,
        image: str,
        arguments: tuple[str, ...],
        inputs_dir: Path,
        limits: SandboxLimits,
        container_name: str,
    ) -> RuntimeResult:
        if "," in str(inputs_dir):
            raise ToolRunnerRefused("ambiguous mount source")
        if self._docker is None:
            raise ToolRunnerRefused("docker CLI is unavailable")
        command = [
            self._docker,
            "run",
            "--pull",
            "never",
            "--rm",
            "--name",
            container_name,
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            str(limits.max_processes),
            "--memory",
            f"{limits.memory_mib}m",
            "--memory-swap",
            f"{limits.memory_mib}m",
            "--log-driver",
            "none",
            "--cpus",
            "1.0",
            "--ulimit",
            f"cpu={limits.cpu_seconds}:{limits.cpu_seconds}",
            "--user",
            "65534:65534",
            "--env",
            "HOME=/work",
            "--env",
            "PATH=/usr/bin:/bin",
            "--mount",
            f"type=bind,src={inputs_dir},dst=/inputs,readonly",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,size={limits.output_bytes}",
            "--tmpfs",
            f"/work:rw,noexec,nosuid,size={limits.output_bytes}",
            image,
            *arguments,
        ]
        # Do not let the CLI inject proxy credentials from the user's Docker config.
        with tempfile.TemporaryDirectory(prefix="hel-docker-config-") as config:
            command[1:1] = ["--config", config]
            try:
                result = self._bounded_process(command, limits, container_name)
            except BaseException:
                self._safe_cancel(container_name)
                raise
            if result.exit_reason != "completed":
                self._safe_cancel(container_name)
            # Treat an ambiguous cleanup as a failed experiment.
            remaining = subprocess.run(
                [self._docker, "ps", "-aq", "--filter", f"name=^/{container_name}$"],
                capture_output=True,
                timeout=5,
                env=self._environment(),
            )
            if remaining.returncode or remaining.stdout.strip():
                if result.exit_code != 125:
                    self._safe_cancel(container_name)
                raise ToolRunnerError("Container removal unconfirmed")
            return result

    def _bounded_process(
        self, command: list[str], limits: SandboxLimits, container_name: str
    ) -> RuntimeResult:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._environment(),
        )
        stdout, stderr = bytearray(), bytearray()
        overflow = threading.Event()
        lock = threading.Lock()

        def drain(stream: object, target: bytearray) -> None:
            assert hasattr(stream, "read1")
            while True:
                chunk = stream.read1(4096)
                if not chunk:
                    return
                with lock:
                    remaining = limits.output_bytes - len(stdout) - len(stderr)
                    target.extend(chunk[: max(0, remaining)])
                    if len(chunk) > remaining:
                        overflow.set()
                        return

        assert process.stdout is not None
        assert process.stderr is not None
        threads = [
            threading.Thread(target=drain, args=(process.stdout, stdout), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, stderr), daemon=True),
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + limits.wall_seconds
        reason = "completed"
        while process.poll() is None:
            if overflow.is_set():
                reason = "output_limit"
                self._safe_cancel(container_name)
                process.terminate()
                break
            if time.monotonic() >= deadline:
                reason = "wall_timeout"
                self._safe_cancel(container_name)
                process.terminate()
                break
            time.sleep(0.01)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._safe_cancel(container_name)
            process.kill()
            process.wait()
            reason = "forced_kill"
        for thread in threads:
            thread.join(timeout=1)
        # A reader can observe overflow after the Docker client has already exited.
        # Still force-remove by name, so a failed --rm cleanup cannot leave a container.
        if overflow.is_set() and reason == "completed":
            self._safe_cancel(container_name)
            reason = "output_limit"
        if any(t.is_alive() for t in threads):
            self._safe_cancel(container_name)
            raise ToolRunnerError("Incomplete output collection")
        process.stdout.close()
        process.stderr.close()
        return RuntimeResult(process.returncode, bytes(stdout), bytes(stderr), reason)

    def _safe_cancel(self, container_name: str) -> None:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            self.cancel(container_name)

    def cancel(self, container_name: str) -> None:
        if self._docker is not None:
            try:
                subprocess.run(
                    [self._docker, "kill", container_name],
                    check=False,
                    capture_output=True,
                    timeout=3,
                    env=self._environment(),
                )
            finally:
                subprocess.run(
                    [self._docker, "rm", "--force", container_name],
                    check=False,
                    capture_output=True,
                    timeout=3,
                    env=self._environment(),
                )


def reference_cases() -> tuple[VerifierCase, ...]:
    """Trusted conformance cases, generated without loading a candidate patch."""
    return tuple(
        VerifierCase(input=value, expected=reconcile_payment(value).model_dump())
        for value in payment_reconciliation_vectors()
    )


class ToolRunner:
    """Run a trusted reference verifier only; candidate execution is unavailable."""

    def __init__(self, runtime: ContainerRuntime, policy: RunnerPolicy) -> None:
        self._runtime = runtime
        self._policy = RunnerPolicy.model_validate(policy.model_dump())

    def verify_reference(
        self,
        patch: ToolPatch,
        limits: SandboxLimits,
        *,
        human_approved: StrictBool,
        execute_candidate: StrictBool = False,
    ) -> VerifierReceipt:
        if type(human_approved) is not bool or type(execute_candidate) is not bool:
            raise ToolRunnerRefused("execution gates must be strict booleans")
        if not human_approved:
            raise ToolRunnerRefused("independent human approval is outstanding")
        if execute_candidate:
            raise ToolRunnerRefused("candidate code execution is disabled")
        try:
            patch = validate_tool_patch(patch)
        except ToolSandboxError as exc:
            raise ToolRunnerRefused(str(exc)) from exc
        limits = SandboxLimits.model_validate(limits.model_dump())
        if not all((limits.network_isolated, limits.immutable_inputs, limits.disposable_workspace)):
            raise ToolRunnerRefused("sandbox limits do not require required isolation")
        if limits.credentials_mounted:
            raise ToolRunnerRefused("credentials must not be mounted")
        if patch.provenance.reviewed_image_digest not in self._policy.trusted_tool_image_digests:
            raise ToolRunnerRefused("candidate image digest is not in the trusted allowlist")
        verifier = self._policy.verifier
        if verifier.image_digest not in self._policy.trusted_verifier_image_digests:
            raise ToolRunnerRefused("verifier image digest is not in the trusted allowlist")
        supported, reason = self._runtime.supports_required_isolation()
        if not supported:
            raise ToolRunnerRefused(f"unsupported host isolation: {reason}")
        for image in (patch.provenance.reviewed_image_digest, verifier.image_digest):
            if self._runtime.local_image_digest(image) != image:
                raise ToolRunnerRefused(f"trusted image is not present locally: {image}")
        cases = reference_cases()
        payload = canonical_json([case.model_dump(mode="json") for case in cases])
        container_name = f"hel-verifier-{patch.patch_sha256[:8]}-{uuid.uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory(prefix="hel-tool-verifier-") as temporary:
            input_dir = Path(temporary)
            os.chmod(input_dir, 0o755)
            cases_path = input_dir / "cases.json"
            cases_path.write_text(payload, encoding="utf-8")
            os.chmod(cases_path, 0o444)
            result = self._runtime.run_verifier(verifier, input_dir, limits, container_name)
        if len(result.stdout) + len(result.stderr) > limits.output_bytes:
            raise ToolRunnerError("runtime returned output beyond the configured bound")
        if result.exit_reason != "completed":
            raise ToolRunnerError(f"trusted verifier did not complete: {result.exit_reason}")
        if result.exit_code != 0:
            raise ToolRunnerError(f"trusted verifier failed with exit code {result.exit_code}")
        try:
            verdict = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise ToolRunnerError("trusted verifier returned invalid JSON") from exc
        if verdict != {"status": "pass", "cases_sha256": sha256_text(payload)}:
            raise ToolRunnerError("trusted verifier did not attest to the exact reference cases")
        return VerifierReceipt(
            patch_sha256=patch.patch_sha256,
            verifier_image_digest=verifier.image_digest,
            command=verifier.command,
            cases_sha256=sha256_text(payload),
            stdout_sha256=sha256(result.stdout).hexdigest(),
            stderr_sha256=sha256(result.stderr).hexdigest(),
            exit_reason=result.exit_reason,
            exit_code=result.exit_code,
            output_bytes=len(result.stdout) + len(result.stderr),
            limits=limits,
            rollback_target_sha256=patch.provenance.parent_sha256,
        )
