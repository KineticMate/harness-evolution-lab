"""Opt-in Docker integration suite for the fixed, synthetic P9 fixture only."""

import os
import subprocess
import uuid
from pathlib import Path

import pytest
from test_tool_runner import candidate, limits

from hel.control.tool_runner import (
    DockerRuntime,
    RunnerPolicy,
    ToolRunner,
    TrustedVerifier,
    reference_cases,
)
from hel.core.util import canonical_json


class ObservedRuntime(DockerRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.started: list[str] = []

    def run_verifier(self, verifier, inputs_dir, limits, container_name):
        self.started.append(container_name)
        return super().run_verifier(verifier, inputs_dir, limits, container_name)


@pytest.fixture
def local():
    runtime = ObservedRuntime()
    image = os.environ["HEL_P9_TEST_IMAGE"]
    verifier = TrustedVerifier(image_digest=image, command=("verify-reference",))
    ok, reason = runtime.supports_required_isolation()
    assert ok, reason
    assert runtime.local_image_digest(image) == image
    spec = limits().model_copy(update={"cpu_seconds": 2, "wall_seconds": 4})
    yield runtime, verifier, spec
    remaining = subprocess.check_output(
        ["docker", "ps", "-a", "--format", "{{.Names}}"],
        env=runtime._environment(),
        text=True,
        timeout=5,
    ).splitlines()
    assert runtime.started and not set(runtime.started).intersection(remaining)


def test_reference_replay(local):
    runtime, verifier, spec = local
    # The test tool is inert metadata. This policy exists only in this test.
    patch = candidate()
    patch = patch.model_copy(
        update={
            "provenance": patch.provenance.model_copy(
                update={"reviewed_image_digest": verifier.image_digest}
            )
        }
    )
    fixture_images = frozenset({verifier.image_digest})
    service = ToolRunner(
        runtime,
        RunnerPolicy(
            trusted_tool_image_digests=fixture_images,
            trusted_verifier_image_digests=fixture_images,
            verifier=verifier,
        ),
    )
    first = service.verify_reference(patch, spec, human_approved=True)
    assert not first.candidate_applied
    assert first == service.verify_reference(patch, spec, human_approved=True)
    print(first.model_dump_json())


@pytest.mark.parametrize("mode", ["isolation", "corrupt", "overflow", "timeout"])
def test_container_boundaries(local, mode, tmp_path: Path):
    runtime, verifier, spec = local
    rows = [case.model_dump(mode="json") for case in reference_cases()]
    if mode == "corrupt":
        rows[1]["expected"]["overpayment_cents"] = 0
    else:
        verifier = verifier.model_copy(update={"command": (*verifier.command, mode)})
    path = tmp_path / "cases.json"
    payload = canonical_json(rows)
    path.write_text(payload)
    path.chmod(0o444)
    tmp_path.chmod(0o755)
    for _ in range(2 if mode == "isolation" else 1):
        result = runtime.run_verifier(verifier, tmp_path, spec, f"hel-p9-{uuid.uuid4().hex}")
        assert list(tmp_path.iterdir()) == [path] and path.read_text() == payload
        assert not result.stderr
        if mode == "isolation":
            assert (result.exit_reason, result.exit_code, result.stdout) == (
                "completed",
                0,
                b"isolated\n",
            )
        elif mode == "corrupt":
            assert result.exit_reason == "completed" and result.exit_code == 2 and not result.stdout
        elif mode == "overflow":
            assert result.exit_reason == "output_limit" and len(result.stdout) == spec.output_bytes
        else:
            assert result.stdout == b"child ready\n" and result.exit_reason == "wall_timeout"
