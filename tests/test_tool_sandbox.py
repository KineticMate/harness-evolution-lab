from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from hel.control.tool_sandbox import (
    HostIsolation,
    PatchProvenance,
    PaymentReconciliationInput,
    SandboxLimits,
    ToolPatch,
    ToolPatchEdit,
    ToolSandboxError,
    payment_reconciliation_vectors,
    plan_sandbox_run,
    reconcile_payment,
    validate_tool_patch,
)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def candidate() -> ToolPatch:
    replacement = "def reconcile(amounts: tuple[int, ...]) -> int:\n    return sum(amounts)\n"
    patch_sha = digest("tools/payment_reconciliation.py\0" + replacement)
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
                replacement=replacement,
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


def isolated_host() -> HostIsolation:
    return HostIsolation(
        os_network_namespace=True,
        cgroup_limits=True,
        child_process_reaper=True,
        read_only_input_mount=True,
        disposable_workspace=True,
        credential_free_mount=True,
    )


def trusted_images() -> frozenset[str]:
    return frozenset({candidate().provenance.reviewed_image_digest})


def test_static_validation_keeps_patch_inert_and_records_parent() -> None:
    patch = validate_tool_patch(candidate())
    assert patch.patch_sha256 == patch.provenance.source_sha256
    assert patch.provenance.parent_sha256 == patch.edits[0].expected_parent_sha256


def test_patch_surface_and_capability_tokens_are_rejected() -> None:
    with pytest.raises(ValidationError, match="outside the P9 allowed edit surface"):
        ToolPatchEdit(path="tests/test_gate.py", expected_parent_sha256="a" * 64, replacement="x")
    with pytest.raises(ValidationError, match="forbidden capability token"):
        ToolPatchEdit(
            path="tools/payment_reconciliation.py",
            expected_parent_sha256="a" * 64,
            replacement="import socket",
        )
    with pytest.raises(ValidationError, match="Tuple should have at least"):
        ToolPatch.model_validate({**candidate().model_dump(), "capabilities": ()})


def test_parent_or_source_digest_mismatch_is_refused() -> None:
    patch = candidate().model_copy(
        update={"provenance": candidate().provenance.model_copy(update={"source_sha256": "c" * 64})}
    )
    with pytest.raises(ToolSandboxError, match="source digest"):
        validate_tool_patch(patch)


def test_plan_is_no_go_without_human_approval_and_never_runs() -> None:
    plan = plan_sandbox_run(
        candidate(),
        limits(),
        isolated_host(),
        human_approved=False,
        trusted_image_digests=trusted_images(),
    )
    assert plan.status == "NO_GO_PENDING_HUMAN_APPROVAL"
    assert plan.rollback_target_sha256 == candidate().provenance.parent_sha256
    assert plan.reasons == ("independent human approval is outstanding",)


def test_plan_refuses_missing_isolation_or_credentials_even_if_approved() -> None:
    unsafe_limits = limits().model_copy(
        update={"network_isolated": False, "credentials_mounted": True}
    )
    plan = plan_sandbox_run(
        candidate(),
        unsafe_limits,
        isolated_host(),
        human_approved=True,
        trusted_image_digests=trusted_images(),
    )
    assert plan.status == "REFUSED"
    assert "OS network isolation is required" in plan.reasons
    assert "credentials must not be mounted" in plan.reasons


def test_plan_refuses_even_an_approved_request_until_a_runner_is_reviewed() -> None:
    plan = plan_sandbox_run(
        candidate(),
        limits(),
        isolated_host(),
        human_approved=True,
        trusted_image_digests=trusted_images(),
    )
    assert plan.status == "REFUSED"
    assert plan.reasons == ("no reviewed sandbox executor is available",)


def test_empty_trusted_image_allowlist_refuses_candidate_supplied_digest() -> None:
    plan = plan_sandbox_run(candidate(), limits(), isolated_host(), human_approved=False)
    assert plan.status == "REFUSED"
    assert "reviewed image digest is not in the trusted allowlist" in plan.reasons


def test_model_copy_cannot_bypass_static_validation_or_strict_types() -> None:
    escaped = candidate().model_copy(update={"capabilities": ()})
    with pytest.raises(ValidationError, match="Tuple should have at least"):
        validate_tool_patch(escaped)
    with pytest.raises(ValidationError):
        PaymentReconciliationInput(order_total_cents="100")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        SandboxLimits(
            cpu_seconds=1,
            wall_seconds=1,
            max_processes=1,
            memory_mib=64,
            output_bytes=1024,
            network_isolated="true",  # type: ignore[arg-type]
            immutable_inputs=True,
            disposable_workspace=True,
        )


def test_reference_reconciliation_is_pure_for_split_duplicate_and_missing_data() -> None:
    split, duplicate, missing = (
        reconcile_payment(vector) for vector in payment_reconciliation_vectors()
    )
    assert split.net_collected_cents == 10_000
    assert split.remaining_cents == 0
    assert duplicate.overpayment_cents == 10_000
    assert missing.status == "review"
    with pytest.raises(ToolSandboxError, match="refund total"):
        reconcile_payment(
            PaymentReconciliationInput(
                order_total_cents=100, captured_amounts_cents=(100,), refunded_total_cents=101
            )
        )
