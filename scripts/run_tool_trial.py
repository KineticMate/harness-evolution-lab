#!/usr/bin/env python3
"""P9.3 owner-approved local experiment. No arbitrary source, model or deployment."""

from __future__ import annotations

import argparse
import inspect
import json
import tempfile
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hel.control.tool_comparison import RecordedReplay, compare_replays
from hel.control.tool_runner import (
    DockerRuntime,
    RuntimeResult,
    ToolRunnerError,
    ToolRunnerRefused,
    TrustedVerifier,
    reference_cases,
)
from hel.control.tool_sandbox import (
    PatchProvenance,
    SandboxLimits,
    ToolPatch,
    ToolPatchEdit,
    reconcile_payment,
    validate_tool_patch,
)
from hel.core.util import canonical_json, sha256_file, sha256_text

IMAGE = "sha256:62dfff558065d2b648ff3cf8e22c3222b92f21d68006d2f3b6e3201260407f14"
VERIFIER = "sha256:a164a15257d81fda2fab03f8d17b75f0a9c8b772797eaff1f9374bb2058d816e"
PARENT = "c05b1c5b96599b2ddcc4c0f710462e3dc4920bfc7379df4305fd4911de3527f8"
LAUNCHER = "5c6bfd09e8390cd3d90461a4e74b8f44b44f28a43df7714d8f3ff5ac9eb46588"
TARGET = "tools/payment_reconciliation.py"
LIMITS = SandboxLimits(
    cpu_seconds=2,
    wall_seconds=4,
    max_processes=2,
    memory_mib=128,
    output_bytes=4096,
    network_isolated=True,
    immutable_inputs=True,
    disposable_workspace=True,
)
APPROVED = {
    "single-pass": "f3cf0ebf2ccc8afe22543cf7a47a554762b60aab013c3773954ec8797f926cca",
    "split-regression": "6843dc72063dd639a924b39bd8926234cf19928eaba356008a2cd08191512e74",
}


def proposals(parent: str) -> tuple[ToolPatch, ...]:
    if sha256_text(parent) != PARENT:
        raise ToolRunnerRefused("unreviewed parent")
    start = parent.index("    if any(")
    end = parent.index("    if reference.refunded_total_cents")
    single_pass = (
        parent[:start]
        + (
            "    captured = 0\n"
            "    for amount in reference.captured_amounts_cents:\n"
            "        if amount < 0:\n"
            '            raise ToolSandboxError("captured amounts cannot be negative")\n'
            "        captured += amount\n"
        )
        + parent[end:]
    )
    regression = parent.replace(
        "overpayment_cents=max(0, net - reference.order_total_cents)",
        "overpayment_cents=reference.captured_amounts_cents[-1]",
    )
    patches = []
    for name, source in [("single-pass", single_pass), ("split-regression", regression)]:
        digest = sha256_text(TARGET + "\0" + source)
        if APPROVED[name] != digest:
            raise ToolRunnerRefused("unreviewed patch")
        patch = ToolPatch(
            patch_id=name,
            provenance=PatchProvenance(
                proposal_id=name,
                submitted_by="p9-local-controlled-trial",
                source_sha256=digest,
                parent_sha256=PARENT,
                reviewed_image_digest=IMAGE,
            ),
            capabilities=("pure",),
            edits=(ToolPatchEdit(path=TARGET, expected_parent_sha256=PARENT, replacement=source),),
        )
        patches.append(validate_tool_patch(patch))
    return tuple(patches)


def stage(path: Path, payload: str) -> None:
    temporary = path.with_suffix(".staging")
    with temporary.open("x", encoding="utf-8") as file:
        file.write(payload)
    temporary.chmod(0o444)
    temporary.replace(path)


def check_workspace(folder: Path, source: str, inputs: str) -> None:
    expected = {
        TARGET: sha256_text(source),
        "launch.py": LAUNCHER,
        "inputs.json": sha256_text(inputs),
    }
    entries = {str(p.relative_to(folder)): p for p in folder.rglob("*")}
    if set(entries) != {*expected, "tools"} or any(p.is_symlink() for p in entries.values()):
        raise ToolRunnerError("unexpected workspace entry")
    for name, digest in expected.items():
        path = entries[name]
        if not path.is_file() or path.stat().st_mode & 0o222 or sha256_file(path) != digest:
            raise ToolRunnerError("workspace integrity failure")


def check_exit(result: RuntimeResult) -> None:
    if result.exit_reason != "completed" or result.stderr or result.exit_code != 0:
        raise ToolRunnerError(f"container failed: {result.exit_reason}, code {result.exit_code}")


def verify(runtime: DockerRuntime, outputs: tuple[dict[str, object], ...] | None) -> bool:
    with tempfile.TemporaryDirectory(prefix="hel-p9-check-") as directory:
        folder = Path(directory)
        folder.chmod(0o755)
        args: tuple[str, ...] = ("verify-reference", "isolation")
        if outputs is not None:
            rows = [
                {"input": case.input.model_dump(mode="json"), "expected": actual}
                for case, actual in zip(reference_cases(), outputs, strict=True)
            ]
            payload = canonical_json(rows)
            stage(folder / "cases.json", payload)
            args = ("verify-reference",)
        result = runtime.run_verifier(
            TrustedVerifier(image_digest=VERIFIER, command=args),
            folder,
            LIMITS,
            "hel-p9-check-" + uuid.uuid4().hex,
        )
        if outputs is not None and result == RuntimeResult(2, b"", b"", "completed"):
            return False
        check_exit(result)
        if outputs is None:
            return result.stdout == b"isolated\n"
        expected = {"status": "pass", "cases_sha256": sha256_text(payload)}
        if result.stdout != (json.dumps(expected) + "\n").encode():
            raise ToolRunnerError("unexpected verifier receipt")
        return True


def replay(
    runtime: DockerRuntime, folder: Path, source: str, inputs: str, patch_sha: str
) -> tuple[RecordedReplay, bool]:
    check_workspace(folder, source, inputs)
    result = runtime._run_container(
        IMAGE,
        ("/usr/local/bin/python3", "-I", "-B", "-S", "/inputs/launch.py"),
        folder,
        LIMITS,
        "hel-p9-tool-" + uuid.uuid4().hex,
    )
    check_exit(result)
    check_workspace(folder, source, inputs)
    rows = json.loads(result.stdout)
    if (
        type(rows) is not list
        or len(rows) != len(reference_cases())
        or any(type(row) is not dict for row in rows)
        or result.stdout != (canonical_json(rows) + "\n").encode()
    ):
        raise ToolRunnerError("ambiguous candidate output")
    # Only the host measures changes to the immutable mounted workspace.
    trace = RecordedReplay(patch_sha, sha256_text(inputs), tuple(rows), writes=0)
    return trace, verify(runtime, trace.results)


def experiment(*, approved: bool = False) -> dict[str, Any]:
    if approved is not True:
        raise ToolRunnerRefused("explicit opt-in required")
    parent = inspect.getsource(reconcile_payment)
    patches = proposals(parent)
    root = Path(__file__).resolve().parents[1]
    launcher = (root / "tests/fixtures/p9-trial/launch.py").read_text()
    if sha256_text(launcher) != LAUNCHER:
        raise ToolRunnerRefused("unreviewed launcher")
    runtime = DockerRuntime()
    ok, reason = runtime.supports_required_isolation()
    if not ok:
        raise ToolRunnerRefused(reason)
    for image in (IMAGE, VERIFIER):
        if runtime.local_image_digest(image) != image:
            raise ToolRunnerRefused("reviewed image unavailable")
    if not verify(runtime, None):
        raise ToolRunnerRefused("isolation probe failed")
    inputs = canonical_json([c.input.model_dump(mode="json") for c in reference_cases()])
    records = []
    with tempfile.TemporaryDirectory(prefix="hel-p9-trial-") as temporary:
        root = Path(temporary)
        immutable = root / "parent.py"
        stage(immutable, parent)
        folder = root / "workspace"
        (folder / "tools").mkdir(parents=True)
        for directory in (folder, folder / "tools"):
            directory.chmod(0o755)
        stage(folder / "inputs.json", inputs)
        stage(folder / "launch.py", launcher)
        target = folder / TARGET
        stage(target, parent)
        baseline, valid = replay(runtime, folder, parent, inputs, PARENT)
        if not valid or canonical_json(baseline.results) != canonical_json(
            [c.expected for c in reference_cases()]
        ):
            raise ToolRunnerError("parent failed verification")
        for patch in patches:
            check_workspace(folder, parent, inputs)
            source = patch.edits[0].replacement
            try:
                stage(target, source)
                runs = [
                    replay(runtime, folder, source, inputs, patch.patch_sha256) for _ in range(2)
                ]
                decision = compare_replays(PARENT, patch, tuple(trace for trace, _ in runs))
                if any(valid != (decision.verdict == "REVIEW_ONLY") for _, valid in runs):
                    raise ToolRunnerError("independent verifier disagreement")
            finally:
                if sha256_file(immutable) != PARENT:
                    raise ToolRunnerError("immutable parent changed")
                stage(target, immutable.read_text())
                restored, valid = replay(runtime, folder, parent, inputs, PARENT)
                if not valid or restored != baseline or sha256_file(target) != PARENT:
                    raise ToolRunnerError("rollback replay failed")
            records.append(
                {
                    "patch_id": patch.patch_id,
                    "patch_sha256": patch.patch_sha256,
                    "source_sha256": sha256_text(source),
                    "decision": asdict(decision),
                    "replays": [
                        {
                            "result_sha256": sha256_text(canonical_json(trace.results)),
                            "exit_reason": "completed",
                            "external_pass": passed,
                            "mounted_writes": trace.writes,
                            "matched": [
                                row == expected
                                for row, expected in zip(
                                    trace.results, baseline.results, strict=True
                                )
                            ],
                        }
                        for trace, passed in runs
                    ],
                    "rollback_sha256": sha256_file(target),
                    "rollback_replayed": True,
                }
            )
    if root.exists():
        raise ToolRunnerError("scratch workspace survived")
    return {
        "schema": "p9-trial-v1",
        "tool_image": IMAGE,
        "verifier_image": VERIFIER,
        "launcher_sha256": LAUNCHER,
        "parent_sha256": PARENT,
        "limits": LIMITS.model_dump(),
        "inputs_sha256": baseline.inputs_sha256,
        "parent_results_sha256": sha256_text(canonical_json(baseline.results)),
        "case_order": ["split", "duplicate", "missing"],
        "trials": records,
        "workspace_removed": True,
        "deployment_authorized": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-reviewed-trial", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("output already exists")
    report = experiment(approved=args.execute_reviewed_trial)
    with args.out.open("x") as output:
        output.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
