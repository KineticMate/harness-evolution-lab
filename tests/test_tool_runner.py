from __future__ import annotations

import json
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

import pytest

from hel.control.tool_runner import (
    ContainerRuntime,
    RunnerPolicy,
    RuntimeResult,
    ToolRunner,
    ToolRunnerError,
    ToolRunnerRefused,
    TrustedVerifier,
    reference_cases,
)
from hel.control.tool_sandbox import PatchProvenance, SandboxLimits, ToolPatch, ToolPatchEdit
from hel.core.util import sha256_text


def candidate() -> ToolPatch:
    source = "def reconcile(amounts: tuple[int, ...]) -> int:\n    return sum(amounts)\n"
    patch_sha = sha256(("tools/payment_reconciliation.py\0" + source).encode()).hexdigest()
    parent = "a" * 64
    return ToolPatch(
        patch_id="payment-reconciliation-1",
        provenance=PatchProvenance(
            proposal_id="proposal-1",
            submitted_by="offline-test",
            source_sha256=patch_sha,
            parent_sha256=parent,
            reviewed_image_digest="sha256:" + "b" * 64,
        ),
        capabilities=("pure",),
        edits=(
            ToolPatchEdit(
                path="tools/payment_reconciliation.py",
                expected_parent_sha256=parent,
                replacement=source,
            ),
        ),
    )


def limits() -> SandboxLimits:
    return SandboxLimits(
        cpu_seconds=5,
        wall_seconds=10,
        max_processes=2,
        memory_mib=128,
        output_bytes=4096,
        network_isolated=True,
        immutable_inputs=True,
        disposable_workspace=True,
    )


def verifier() -> TrustedVerifier:
    return TrustedVerifier(image_digest="sha256:" + "c" * 64, command=("verify-reference",))


@dataclass
class FakeRuntime(ContainerRuntime):
    supported: bool = True
    images: set[str] = field(default_factory=set)
    calls: int = 0
    payloads: list[str] = field(default_factory=list)
    result: RuntimeResult | None = None

    def supports_required_isolation(self) -> tuple[bool, str]:
        return self.supported, "fake isolation"

    def local_image_digest(self, image_digest: str) -> str | None:
        return image_digest if image_digest in self.images else None

    def run_verifier(
        self, spec: TrustedVerifier, inputs: Path, sandbox: SandboxLimits, name: str
    ) -> RuntimeResult:
        self.calls += 1
        payload = (inputs / "cases.json").read_text()
        self.payloads.append(payload)
        return self.result or RuntimeResult(
            0,
            json.dumps({"status": "pass", "cases_sha256": sha256_text(payload)}).encode(),
            b"",
            "completed",
        )

    def cancel(self, container_name: str) -> None:
        pass


def runner(fake: FakeRuntime | None = None) -> tuple[ToolRunner, FakeRuntime]:
    fake = fake or FakeRuntime(
        images={candidate().provenance.reviewed_image_digest, verifier().image_digest}
    )
    policy = RunnerPolicy(
        trusted_tool_image_digests=frozenset({candidate().provenance.reviewed_image_digest}),
        trusted_verifier_image_digests=frozenset({verifier().image_digest}),
        verifier=verifier(),
    )
    return ToolRunner(fake, policy), fake


def test_human_gate_and_candidate_execution_deny_before_runtime() -> None:
    service, fake = runner()
    with pytest.raises(ToolRunnerRefused, match="human approval"):
        service.verify_reference(candidate(), limits(), human_approved=False)
    with pytest.raises(ToolRunnerRefused, match="candidate code execution is disabled"):
        service.verify_reference(candidate(), limits(), human_approved=True, execute_candidate=True)
    assert fake.calls == 0


def test_unsupported_host_and_missing_image_refuse() -> None:
    service, fake = runner(FakeRuntime(supported=False))
    with pytest.raises(ToolRunnerRefused, match="unsupported host"):
        service.verify_reference(candidate(), limits(), human_approved=True)
    assert fake.calls == 0
    service, fake = runner(FakeRuntime(images=set()))
    with pytest.raises(ToolRunnerRefused, match="not present locally"):
        service.verify_reference(candidate(), limits(), human_approved=True)
    assert fake.calls == 0


def test_trusted_verifier_is_deterministic_and_preserves_immutable_rollback() -> None:
    service, fake = runner()
    first = service.verify_reference(candidate(), limits(), human_approved=True)
    second = service.verify_reference(candidate(), limits(), human_approved=True)
    assert first.cases_sha256 == second.cases_sha256
    assert first.rollback_target_sha256 == candidate().provenance.parent_sha256
    assert first.patch_sha256 == candidate().patch_sha256
    assert not first.candidate_applied
    assert fake.payloads[0] == fake.payloads[1]


def test_bad_attestation_and_oversized_output_fail() -> None:
    images = {candidate().provenance.reviewed_image_digest, verifier().image_digest}
    service, _ = runner(
        FakeRuntime(images=images, result=RuntimeResult(0, b"{}", b"", "completed"))
    )
    with pytest.raises(ToolRunnerError, match="did not attest"):
        service.verify_reference(candidate(), limits(), human_approved=True)
    service, _ = runner(
        FakeRuntime(images=images, result=RuntimeResult(0, b"x" * 4097, b"", "completed"))
    )
    with pytest.raises(ToolRunnerError, match="output beyond"):
        service.verify_reference(candidate(), limits(), human_approved=True)


def test_reference_cases_cover_required_comparisons() -> None:
    cases = reference_cases()
    assert cases[0].expected["remaining_cents"] == 0
    assert cases[1].expected["overpayment_cents"] == 10_000
    assert cases[2].expected["status"] == "review"


def test_inert_replays_keep_parent_after_wrong_duplicate_unstable_or_write():
    from dataclasses import replace

    from hel.control.tool_comparison import RecordedReplay, compare_replays
    from hel.core.util import canonical_json

    patch = candidate()
    parent = patch.provenance.parent_sha256
    inputs = sha256_text(
        canonical_json([c.input.model_dump(mode="json") for c in reference_cases()])
    )
    split = dict(
        status="reconciled",
        captured_total_cents=10000,
        net_collected_cents=10000,
        remaining_cents=0,
        overpayment_cents=0,
    )
    duplicate = dict(
        split, captured_total_cents=20000, net_collected_cents=20000, overpayment_cents=10000
    )
    missing = dict(
        status="review",
        captured_total_cents=None,
        net_collected_cents=None,
        remaining_cents=None,
        overpayment_cents=None,
    )
    ok = RecordedReplay(patch.patch_sha256, inputs, (split, duplicate, missing), 0)
    assert compare_replays(parent, patch, (ok, ok)).verdict == "REVIEW_ONLY"
    bad = replace(ok, results=(split, split, missing))
    for pair in [
        (ok, bad),
        (bad, bad),
        (ok,),
        (ok, replace(ok, writes=1)),
        (ok, replace(ok, inputs_sha256="wrong")),
    ]:
        result = compare_replays(parent, patch, pair)
        assert result.verdict == "REJECTED"
        assert not result.deployment_authorized and result.retained_sha256 == parent


def test_supervisor_bounds_harmless_local_stream_and_timeout(monkeypatch):
    """Test the local process supervisor, with no Docker or submitted code."""
    import sys

    from hel.control.tool_runner import DockerRuntime

    runtime = DockerRuntime(docker_bin="unused")
    cancelled = []
    monkeypatch.setattr(runtime, "cancel", cancelled.append)
    spec = limits().model_copy(update={"wall_seconds": 1})
    for name, script in [
        ("output_limit", "print('x'*12000)"),
        ("output_limit", "import time; print('x'*4096, flush=True); time.sleep(10)"),
        ("wall_timeout", "import time; time.sleep(10)"),
    ]:
        observed = runtime._bounded_process([sys.executable, "-I", "-c", script], spec, name)
        assert observed.exit_reason == name
        assert len(observed.stdout) + len(observed.stderr) <= spec.output_bytes
        assert name in cancelled


def test_daemon_admission_requires_local_seccomp_and_all_cgroup_controls(monkeypatch):
    import subprocess

    from hel.control.tool_runner import DockerRuntime

    runtime = DockerRuntime()
    monkeypatch.setattr(runtime, "_docker", "docker")
    monkeypatch.setenv("DOCKER_HOST", "tcp://example.invalid:2375")
    controls = ("MemoryLimit", "SwapLimit", "PidsLimit", "CpuCfsPeriod", "CpuCfsQuota")
    info = dict.fromkeys(controls, True)
    info.update(OSType="linux", CgroupVersion="2", SecurityOptions=["name=seccomp,profile=builtin"])

    def report(command, **kwargs):
        assert kwargs["env"]["DOCKER_HOST"] == "unix:///var/run/docker.sock"
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(info))

    monkeypatch.setattr(subprocess, "run", report)
    assert runtime.supports_required_isolation()[0]
    for key in list(info):
        saved = info.pop(key)
        assert not runtime.supports_required_isolation()[0]
        info[key] = saved
    info["SecurityOptions"] = ["name=seccomp,profile=unconfined"]
    assert not runtime.supports_required_isolation()[0]
