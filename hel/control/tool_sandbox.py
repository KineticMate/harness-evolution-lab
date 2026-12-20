"""Non-executing static admission prototype for the future P9 tool sandbox.

This module deliberately does not execute, import, write, or apply submitted patches.
It only validates typed proposals and emits fail-closed execution plans; ``plan_sandbox_run``
never returns an executable approval because no OS sandbox runner is integrated here yet.
"""

from __future__ import annotations

import re
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator


class ToolSandboxError(ValueError):
    """A patch or execution plan failed a mandatory safety precondition."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_PATHS = frozenset({"tools/payment_reconciliation.py"})
_FORBIDDEN_PATH_PARTS = frozenset(
    {
        "pyproject.toml",
        "poetry.lock",
        "uv.lock",
        "requirements.txt",
        "control/release_gate.yaml",
    }
)
# Coarse static pre-filter only — never a Python security boundary. Real execution
# isolation must come from an OS/container sandbox with no network or credentials.
_SUSPICIOUS_TOKENS = (
    "subprocess",
    "socket",
    "requests",
    "urllib",
    "open(",
    "os.",
    "pathlib",
)


class PatchProvenance(_Frozen):
    """Auditable origin data; it is not an approval to execute code."""

    proposal_id: str = Field(min_length=1, max_length=128)
    submitted_by: str = Field(min_length=1, max_length=128)
    source_sha256: str
    parent_sha256: str
    reviewed_image_digest: str

    @model_validator(mode="after")
    def _digests_are_explicit(self) -> PatchProvenance:
        for field in ("source_sha256", "parent_sha256"):
            if not _DIGEST.fullmatch(getattr(self, field)):
                raise ValueError(f"{field} must be a lowercase sha256 digest")
        if not self.reviewed_image_digest.startswith("sha256:") or not _DIGEST.fullmatch(
            self.reviewed_image_digest.removeprefix("sha256:")
        ):
            raise ValueError("reviewed_image_digest must be an immutable sha256 image digest")
        return self


class ToolPatchEdit(_Frozen):
    """One proposed replacement, held as inert text only."""

    path: str
    expected_parent_sha256: str
    replacement: str = Field(min_length=1, max_length=16_384)

    @model_validator(mode="after")
    def _safe_edit_surface(self) -> ToolPatchEdit:
        if self.path.startswith("/") or ".." in self.path.split("/"):
            raise ValueError("patch paths must be relative and cannot traverse parents")
        if self.path in _FORBIDDEN_PATH_PARTS or self.path not in _ALLOWED_PATHS:
            raise ValueError(f"path {self.path!r} is outside the P9 allowed edit surface")
        if not _DIGEST.fullmatch(self.expected_parent_sha256):
            raise ValueError("expected_parent_sha256 must be a lowercase sha256 digest")
        if any(token in self.replacement for token in _SUSPICIOUS_TOKENS):
            raise ValueError("replacement contains a forbidden capability token")
        return self


class ToolPatch(_Frozen):
    """Typed, inert candidate for the one P9.3 reconciliation tool surface."""

    patch_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    provenance: PatchProvenance
    capabilities: tuple[Literal["pure"], ...] = Field(min_length=1, max_length=1)
    edits: tuple[ToolPatchEdit, ...] = Field(min_length=1, max_length=1)

    @model_validator(mode="after")
    def _only_pure_capability_is_declared(self) -> ToolPatch:
        if self.capabilities != ("pure",):
            raise ValueError("P9 candidates must explicitly declare only the pure capability")
        return self

    @property
    def patch_sha256(self) -> str:
        payload = "\n".join(f"{edit.path}\0{edit.replacement}" for edit in self.edits)
        return sha256(payload.encode("utf-8")).hexdigest()


class SandboxLimits(_Frozen):
    """Required limits for a future runner; no host enforcement exists yet."""

    cpu_seconds: int = Field(ge=1, le=60)
    wall_seconds: int = Field(ge=1, le=120)
    max_processes: int = Field(ge=1, le=8)
    memory_mib: int = Field(ge=64, le=1024)
    output_bytes: int = Field(ge=1_024, le=1_048_576)
    network_isolated: StrictBool
    immutable_inputs: StrictBool
    disposable_workspace: StrictBool
    credentials_mounted: StrictBool = False


class HostIsolation(_Frozen):
    """Evidence supplied by a future host adapter, not inferred from this process."""

    os_network_namespace: StrictBool
    cgroup_limits: StrictBool
    child_process_reaper: StrictBool
    read_only_input_mount: StrictBool
    disposable_workspace: StrictBool
    credential_free_mount: StrictBool


class SandboxPlan(_Frozen):
    """A non-executable plan with an immutable rollback target."""

    status: Literal["NO_GO_PENDING_HUMAN_APPROVAL", "REFUSED"]
    patch_id: str
    patch_sha256: str
    image_digest: str
    immutable_parent_sha256: str
    rollback_target_sha256: str
    limits: SandboxLimits
    reasons: tuple[str, ...]


class PaymentReconciliationInput(_Frozen):
    """Cents-only input for the trusted, pure reference conformance fixture."""

    order_total_cents: StrictInt = Field(ge=0)
    captured_amounts_cents: tuple[StrictInt, ...] | None = None
    refunded_total_cents: StrictInt = Field(default=0, ge=0)


class PaymentReconciliationResult(_Frozen):
    status: Literal["reconciled", "review"]
    captured_total_cents: int | None
    net_collected_cents: int | None
    remaining_cents: int | None
    overpayment_cents: int | None


def reconcile_payment(reference: PaymentReconciliationInput) -> PaymentReconciliationResult:
    """Pure reference reconciliation: no I/O, mutation, clocks, or side effects."""
    if reference.captured_amounts_cents is None:
        return PaymentReconciliationResult(
            status="review",
            captured_total_cents=None,
            net_collected_cents=None,
            remaining_cents=None,
            overpayment_cents=None,
        )
    if any(amount < 0 for amount in reference.captured_amounts_cents):
        raise ToolSandboxError("captured amounts cannot be negative")
    captured = sum(reference.captured_amounts_cents)
    if reference.refunded_total_cents > captured:
        raise ToolSandboxError("refund total cannot exceed captured total")
    net = captured - reference.refunded_total_cents
    return PaymentReconciliationResult(
        status="reconciled",
        captured_total_cents=captured,
        net_collected_cents=net,
        remaining_cents=max(0, reference.order_total_cents - net),
        overpayment_cents=max(0, net - reference.order_total_cents),
    )


def payment_reconciliation_vectors() -> tuple[PaymentReconciliationInput, ...]:
    """Deterministic conformance inputs. Candidate code is never invoked here."""
    return (
        PaymentReconciliationInput(order_total_cents=10_000, captured_amounts_cents=(5_000, 5_000)),
        PaymentReconciliationInput(
            order_total_cents=10_000, captured_amounts_cents=(10_000, 10_000)
        ),
        PaymentReconciliationInput(order_total_cents=10_000, captured_amounts_cents=None),
    )


def validate_tool_patch(patch: ToolPatch) -> ToolPatch:
    """Perform static checks only; accepting a patch never authorizes execution."""
    # ``model_copy`` deliberately skips validation in Pydantic. Rebuild from plain
    # data at the trust boundary so an internal caller cannot bypass validators.
    patch = ToolPatch.model_validate(patch.model_dump())
    edit = patch.edits[0]
    if edit.expected_parent_sha256 != patch.provenance.parent_sha256:
        raise ToolSandboxError("edit parent digest does not match the immutable provenance parent")
    if patch.provenance.source_sha256 != patch.patch_sha256:
        raise ToolSandboxError("provenance source digest does not match inert patch content")
    return patch


def plan_sandbox_run(
    patch: ToolPatch,
    limits: SandboxLimits,
    host: HostIsolation,
    *,
    human_approved: StrictBool,
    trusted_image_digests: frozenset[str] = frozenset(),
) -> SandboxPlan:
    """Build a fail-closed plan. It never starts a process or applies a patch."""
    limits = SandboxLimits.model_validate(limits.model_dump())
    host = HostIsolation.model_validate(host.model_dump())
    if type(human_approved) is not bool:
        raise ToolSandboxError("human_approved must be a strict boolean")
    reasons: list[str] = []
    try:
        validate_tool_patch(patch)
    except ToolSandboxError as exc:
        reasons.append(str(exc))
    if patch.provenance.reviewed_image_digest not in trusted_image_digests:
        reasons.append("reviewed image digest is not in the trusted allowlist")
    if not limits.network_isolated:
        reasons.append("OS network isolation is required")
    if not limits.immutable_inputs:
        reasons.append("immutable input mount is required")
    if not limits.disposable_workspace:
        reasons.append("disposable workspace is required")
    if limits.credentials_mounted:
        reasons.append("credentials must not be mounted")
    missing = [name for name, enabled in host.model_dump().items() if not enabled]
    if missing:
        reasons.append(f"host isolation evidence missing: {', '.join(missing)}")
    if not human_approved:
        reasons.append("independent human approval is outstanding")
    else:
        reasons.append("no reviewed sandbox executor is available")
    status: Literal["NO_GO_PENDING_HUMAN_APPROVAL", "REFUSED"]
    no_go_only = reasons == ["independent human approval is outstanding"]
    status = "NO_GO_PENDING_HUMAN_APPROVAL" if no_go_only else "REFUSED"
    return SandboxPlan(
        status=status,
        patch_id=patch.patch_id,
        patch_sha256=patch.patch_sha256,
        image_digest=patch.provenance.reviewed_image_digest,
        immutable_parent_sha256=patch.provenance.parent_sha256,
        rollback_target_sha256=patch.provenance.parent_sha256,
        limits=limits,
        reasons=tuple(reasons),
    )
