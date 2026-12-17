"""Authenticated local task service over the verified runtime boundary.

This module deliberately has no HTTP server or transport dependency.  It owns
authorization, request idempotency and safe status projection; trusted runtime
handlers own execution and return the unmodified :class:`RunResult` that made
their decision.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from threading import RLock
from typing import Protocol

from hel.core.util import canonical_json, sha256_text
from hel.runtime.loop import RunResult, RunStatus, Verification
from hel.runtime.memory import MemoryScope
from hel.runtime.trace import Trace


def _scope_data(scope: MemoryScope) -> dict[str, str | None]:
    return {
        "tenant_id": scope.tenant_id,
        "workspace_id": scope.workspace_id,
        "user_id": scope.user_id,
        "agent_id": scope.agent_id,
        "dataset_version": scope.dataset_version,
    }


class TaskStatus(StrEnum):
    PENDING = "pending"
    EXECUTING = "executing"
    VERIFIED = "verified"
    REJECTED = "rejected"
    ESCALATED = "escalated"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ServiceRequest:
    """An authenticated, scope-bound local runtime request."""

    scope: MemoryScope
    idempotency_key: str
    goal: str

    def __post_init__(self) -> None:
        if not isinstance(self.scope, MemoryScope):
            raise TypeError("scope must be a MemoryScope")
        if not isinstance(self.idempotency_key, str) or not self.idempotency_key.strip():
            raise ValueError("idempotency_key must be a nonempty string")
        if not isinstance(self.goal, str) or not self.goal.strip():
            raise ValueError("goal must be a nonempty string")

    @property
    def digest(self) -> str:
        return sha256_text(canonical_json({"scope": _scope_data(self.scope), "goal": self.goal}))


@dataclass(frozen=True, slots=True)
class ExecutionSummary:
    """Trusted handler output; observations and receipts remain private."""

    run: RunResult
    category: str
    evidence: Mapping[str, str] = field(default_factory=dict)
    reconciliation_required: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.run, RunResult):
            raise TypeError("run must be a RunResult")
        if not isinstance(self.category, str) or not self.category.strip():
            raise ValueError("category must be a nonempty string")
        if any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in self.evidence.items()
        ):
            raise TypeError("evidence must map strings to strings")


class TrustedHandler(Protocol):
    """Explicit trust boundary for execution and P15 verification."""

    def run(
        self, request: ServiceRequest, is_cancelled: Callable[[], bool]
    ) -> ExecutionSummary: ...


@dataclass(frozen=True, slots=True)
class TaskView:
    task_id: str
    status: TaskStatus
    category: str | None
    evidence: Mapping[str, str]
    stop_reason: str | None
    reconciliation_required: bool


@dataclass(slots=True)
class _Task:
    request: ServiceRequest
    handler: TrustedHandler
    task_id: str
    status: TaskStatus = TaskStatus.PENDING
    cancelled: bool = False
    summary: ExecutionSummary | None = None


class LocalTaskService:
    """In-process API with exact `MemoryScope` authorization at every endpoint."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._tasks: dict[str, _Task] = {}
        self._idempotency: dict[tuple[MemoryScope, str], tuple[str, str]] = {}

    def create(self, request: ServiceRequest, handler: TrustedHandler) -> TaskView:
        if not isinstance(request, ServiceRequest):
            raise TypeError("request must be a ServiceRequest")
        key = (request.scope, request.idempotency_key)
        with self._lock:
            existing = self._idempotency.get(key)
            if existing is not None:
                task_id, digest = existing
                if digest != request.digest:
                    raise ValueError("idempotency key was reused with a different request")
                return self._view(self._tasks[task_id])
            identity = {"scope": _scope_data(request.scope), "key": request.idempotency_key}
            task_id = sha256_text(canonical_json(identity))[:24]
            task = _Task(request=request, handler=handler, task_id=task_id)
            self._tasks[task_id] = task
            self._idempotency[key] = (task_id, request.digest)
            return self._view(task)

    def get(self, scope: MemoryScope, task_id: str) -> TaskView:
        with self._lock:
            return self._view(self._authorized(scope, task_id))

    def cancel(self, scope: MemoryScope, task_id: str) -> TaskView:
        with self._lock:
            task = self._authorized(scope, task_id)
            task.cancelled = True
            if task.status is TaskStatus.PENDING:
                task.status = TaskStatus.CANCELLED
                task.summary = ExecutionSummary(
                    RunResult(RunStatus.CANCELLED, (), stop_reason="cancellation requested"),
                    "cancelled",
                )
            return self._view(task)

    def run(self, scope: MemoryScope, task_id: str) -> TaskView:
        with self._lock:
            task = self._authorized(scope, task_id)
            if task.status is not TaskStatus.PENDING:
                return self._view(task)
            task.status = TaskStatus.EXECUTING
        try:
            summary = task.handler.run(task.request, lambda: self._cancelled(task))
        except Exception:
            summary = ExecutionSummary(
                RunResult(RunStatus.EXECUTION_FAILED, (), stop_reason="trusted handler failed"),
                "handler_failure",
            )
        with self._lock:
            task.summary = summary
            task.status = self._terminal_status(summary, task.cancelled)
            return self._view(task)

    def _authorized(self, scope: MemoryScope, task_id: str) -> _Task:
        if not isinstance(scope, MemoryScope):
            raise TypeError("scope must be a MemoryScope")
        task = self._tasks.get(task_id)
        if task is None:
            raise KeyError("unknown task")
        if task.request.scope != scope:
            raise PermissionError("cross-scope task access denied")
        return task

    def _cancelled(self, task: _Task) -> bool:
        with self._lock:
            return task.cancelled

    @staticmethod
    def _terminal_status(summary: ExecutionSummary, cancelled: bool) -> TaskStatus:
        # A possible unmatched write must be reconciled even if another field
        # claims success or a late caller asks to cancel the task.
        if summary.reconciliation_required:
            return TaskStatus.ESCALATED
        if cancelled or summary.run.status is RunStatus.CANCELLED:
            return TaskStatus.CANCELLED
        verification = summary.run.verification
        if (
            summary.run.status is RunStatus.VERIFIED
            and verification
            and verification.passed
            and verification.terminal
        ):
            return TaskStatus.VERIFIED
        if summary.run.status is RunStatus.NO_PLAN:
            return TaskStatus.ESCALATED
        return TaskStatus.REJECTED

    @staticmethod
    def _view(task: _Task) -> TaskView:
        summary = task.summary
        status = task.status
        return TaskView(
            task_id=task.task_id,
            status=status,
            category=summary.category
            if summary
            and summary.category
            in {"handoff", "clarification", "cancelled", "scope_denied", "handler_failure"}
            else None,
            evidence=_public_evidence(summary.evidence) if summary else {},
            stop_reason=_public_stop_reason(status),
            reconciliation_required=bool(summary and summary.reconciliation_required),
        )


def _public_stop_reason(status: TaskStatus) -> str | None:
    return {
        TaskStatus.VERIFIED: "verification passed",
        TaskStatus.REJECTED: "verification not passed",
        TaskStatus.ESCALATED: "reconciliation required",
        TaskStatus.CANCELLED: "cancellation requested",
    }.get(status)


def _public_evidence(evidence: Mapping[str, str]) -> dict[str, str]:
    """Keep stable trace identifiers, but never project arbitrary handler text."""
    return {
        key: value
        for key, value in evidence.items()
        if key == "trace" and len(value) == 64 and all(char in "0123456789abcdef" for char in value)
    }


class HandoffRecordHandler:
    """Adapt a local ``handoff.record`` callable without inspecting receipts."""

    def __init__(self, record: Callable[[], Trace], scope: MemoryScope) -> None:
        self._record = record
        self._scope = scope

    def run(self, request: ServiceRequest, is_cancelled: Callable[[], bool]) -> ExecutionSummary:
        from hel.runtime import handoff

        if request.scope != self._scope or request.scope != handoff.SCOPE:
            return ExecutionSummary(
                RunResult(RunStatus.CAPABILITY_DENIED, (), stop_reason="scope denied"),
                "scope_denied",
            )
        if request.goal != handoff.dev_case().input.request:
            return ExecutionSummary(RunResult(RunStatus.NO_PLAN, ()), "clarification")
        if is_cancelled():
            return ExecutionSummary(
                RunResult(RunStatus.CANCELLED, (), stop_reason="cancellation requested"),
                "cancelled",
            )
        trace = self._record()
        raw_status = trace.result.get("status")
        try:
            status = RunStatus(str(raw_status))
        except ValueError:
            status = RunStatus.EXECUTION_FAILED
        raw_verification = trace.result.get("verification")
        verification = None
        if isinstance(raw_verification, dict):
            passed = raw_verification.get("passed")
            terminal = raw_verification.get("terminal")
            reason = raw_verification.get("reason")
            if type(passed) is bool and type(terminal) is bool and isinstance(reason, str):
                verification = Verification(passed, terminal, reason)
        reconciliation = trace.result.get("reconciliation_required") is True
        return ExecutionSummary(
            RunResult(
                status,
                (),
                verification=verification,
                stop_reason=(
                    trace.result.get("stop_reason")
                    if isinstance(trace.result.get("stop_reason"), str)
                    else None
                ),
            ),
            "handoff",
            {"trace": sha256_text(canonical_json(trace.model_dump(mode="json")))},
            reconciliation_required=reconciliation,
        )
