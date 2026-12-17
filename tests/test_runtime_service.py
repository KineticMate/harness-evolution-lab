"""Local service contracts around the P15 verified-runtime boundary."""

from __future__ import annotations

import pytest

from hel.runtime import handoff
from hel.runtime.loop import RunResult, RunStatus, Verification
from hel.runtime.memory import MemoryScope
from hel.runtime.service import (
    ExecutionSummary,
    HandoffRecordHandler,
    LocalTaskService,
    ServiceRequest,
    TaskStatus,
)

SCOPE = MemoryScope("tenant", "workspace", "user", "agent", "v1")
OTHER_SCOPE = MemoryScope("tenant", "other", "user", "agent", "v1")


class Handler:
    def __init__(self, result: RunResult, *, reconciliation_required: bool = False) -> None:
        self.result = result
        self.reconciliation_required = reconciliation_required
        self.calls = 0

    def run(self, request: ServiceRequest, is_cancelled):
        self.calls += 1
        return ExecutionSummary(
            self.result,
            "test",
            {"trace": "a" * 64, "secret": "must-not-leak"},
            self.reconciliation_required,
        )


def verified() -> RunResult:
    return RunResult(RunStatus.VERIFIED, (), Verification(True, True, "verified"))


def test_scope_authorization_idempotency_and_redaction():
    service = LocalTaskService()
    handler = Handler(verified())
    request = ServiceRequest(SCOPE, "request-1", "help")
    task = service.create(request, handler)
    assert service.create(request, handler) == task
    with pytest.raises(ValueError, match="different request"):
        service.create(ServiceRequest(SCOPE, "request-1", "different"), handler)
    with pytest.raises(PermissionError):
        service.get(OTHER_SCOPE, task.task_id)
    final = service.run(SCOPE, task.task_id)
    assert final.status is TaskStatus.VERIFIED
    assert final.evidence == {"trace": "a" * 64}
    assert final.stop_reason == "verification passed"
    assert "must-not-leak" not in repr(final)


def test_only_real_terminal_verifier_can_publish_verified():
    service = LocalTaskService()
    forged = Handler(RunResult(RunStatus.VERIFIED, (), Verification(True, False, "not terminal")))
    task = service.create(ServiceRequest(SCOPE, "forged", "help"), forged)
    assert service.run(SCOPE, task.task_id).status is TaskStatus.REJECTED


def test_cancel_before_execution_and_late_cancel_are_visible_and_safe():
    service = LocalTaskService()
    handler = Handler(verified())
    task = service.create(ServiceRequest(SCOPE, "cancel", "help"), handler)
    assert service.cancel(SCOPE, task.task_id).status is TaskStatus.CANCELLED
    assert service.run(SCOPE, task.task_id).status is TaskStatus.CANCELLED
    assert handler.calls == 0

    reconciling = Handler(verified(), reconciliation_required=True)
    late = service.create(ServiceRequest(SCOPE, "late", "help"), reconciling)
    # The handler sees a cancellation only after its outcome is available.
    original = reconciling.run

    def cancel_during(request, is_cancelled):
        service.cancel(SCOPE, late.task_id)
        return original(request, is_cancelled)

    reconciling.run = cancel_during
    final = service.run(SCOPE, late.task_id)
    assert final.status is TaskStatus.ESCALATED
    assert final.reconciliation_required is True


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("ok", TaskStatus.VERIFIED),
        ("false_ack", TaskStatus.REJECTED),
        ("lost_ack", TaskStatus.ESCALATED),
    ],
)
def test_handoff_adapter_uses_actual_trace_result(mode, expected):
    service = LocalTaskService()
    handler = HandoffRecordHandler(lambda: handoff.record(mode=mode), handoff.SCOPE)
    task = service.create(
        ServiceRequest(handoff.SCOPE, f"handoff-{mode}", handoff.dev_case().input.request), handler
    )
    result = service.run(handoff.SCOPE, task.task_id)
    assert result.status is expected
    assert result.evidence["trace"]
    assert result.reconciliation_required is (mode == "lost_ack")


def test_unrelated_goal_cannot_trigger_fixture_write():
    service = LocalTaskService()
    handler = HandoffRecordHandler(lambda: pytest.fail("unexpected write"), handoff.SCOPE)
    task = service.create(ServiceRequest(handoff.SCOPE, "unrelated", "Cancel order 1001"), handler)
    result = service.run(handoff.SCOPE, task.task_id)
    assert result.status is TaskStatus.ESCALATED
    assert result.category == "clarification"
    assert result.evidence == {}
