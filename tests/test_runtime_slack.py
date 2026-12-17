"""Offline signed interaction adapter contracts."""

from __future__ import annotations

import pytest

from hel.runtime.loop import RunResult, RunStatus, Verification
from hel.runtime.memory import MemoryScope
from hel.runtime.service import (
    ExecutionSummary,
    LocalTaskService,
    ServiceRequest,
    TaskStatus,
    TaskView,
)
from hel.runtime.slack import OutboundStub, SlackAdapter, SlackInteraction


class Handler:
    def __init__(self, result: RunResult, category: str = "test") -> None:
        self.result = result
        self.category = category

    def run(self, request: ServiceRequest, is_cancelled):
        return ExecutionSummary(self.result, self.category, {"secret": "not-public"})


def interaction(timestamp: int = 1_000) -> SlackInteraction:
    return SlackInteraction("event-1", timestamp, "tenant", "workspace", "user", "Please help")


def adapter(handler: Handler, *, clock=lambda: 1_000) -> SlackAdapter:
    return SlackAdapter(
        "local-secret",
        LocalTaskService(),
        handler,
        agent_id="agent",
        dataset_version="v1",
        clock=clock,
    )


def test_signed_interaction_is_idempotent_and_rejects_tampering_or_staleness():
    app = adapter(Handler(RunResult(RunStatus.NO_PLAN, ())))
    event = interaction()
    signature = app.sign(event)
    first = app.accept(event, signature)
    assert app.accept(event, signature).task_id == first.task_id
    with pytest.raises(PermissionError, match="signature"):
        app.accept(event, "v0=bad")
    stale = adapter(Handler(RunResult(RunStatus.NO_PLAN, ())), clock=lambda: 2_000)
    with pytest.raises(PermissionError, match="stale"):
        stale.accept(event, stale.sign(event))


def test_completion_is_not_rendered_before_real_verification_and_delivery_retries_are_safe():
    app = adapter(Handler(RunResult(RunStatus.VERIFIED, (), Verification(True, True, "ok"))))
    event = interaction()
    pending = app.accept(event, app.sign(event))
    outbound = OutboundStub()
    assert app.response(pending, outbound).text == "Request accepted and queued."
    scope = MemoryScope("tenant", "workspace", "user", "agent", "v1")
    final = app._service.run(scope, pending.task_id)
    assert final.status is TaskStatus.VERIFIED
    delivered = app.response(final, outbound)
    assert delivered.text == "Request completed and independently verified."
    assert app.response(final, outbound) == delivered
    with pytest.raises(ValueError, match="different message"):
        outbound.deliver(type(delivered)(delivered.delivery_id, delivered.task_id, "altered"))
    with pytest.raises(ValueError, match="stale"):
        app.response(pending, outbound)
    with pytest.raises(ValueError, match="stale"):
        app.response(
            TaskView(final.task_id, TaskStatus.REJECTED, None, {}, None, False),
            outbound,
        )


def test_rejected_outcome_redacts_handler_text_and_clarification_has_consistent_copy():
    rejected = adapter(Handler(RunResult(RunStatus.REJECTED, (), stop_reason="private failure")))
    event = interaction()
    pending = rejected.accept(event, rejected.sign(event))
    scope = MemoryScope("tenant", "workspace", "user", "agent", "v1")
    final = rejected._service.run(scope, pending.task_id)
    assert rejected.render(final) == "Work could not be verified."
    assert "private" not in repr(final)

    clarification = adapter(Handler(RunResult(RunStatus.REJECTED, ()), "clarification"))
    task = clarification.accept(event, clarification.sign(event))
    final = clarification._service.run(scope, task.task_id)
    assert clarification.render(final) == "More information is needed before work can continue."


def test_untrusted_view_cannot_announce_completion():
    from dataclasses import replace

    app = adapter(Handler(RunResult(RunStatus.NO_PLAN, ()), "clarification"))
    event = interaction()
    pending = app.accept(event, app.sign(event))
    stub = OutboundStub()
    with pytest.raises(ValueError):
        app.response(replace(pending, status=TaskStatus.VERIFIED), stub)
    assert not stub.messages
    final = app._service.run(
        MemoryScope("tenant", "workspace", "user", "agent", "v1"), pending.task_id
    )
    assert "More information" in app.response(final, stub).text
