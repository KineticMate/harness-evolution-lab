"""Offline drill from signed fixture input to a review-only reconciliation queue."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from hel.core.util import read_json
from hel.runtime import handoff
from hel.runtime.helpdesk import Delivery
from hel.runtime.proposals import ProposalEngine, ProposalPolicy, ProposalQueue, WorkSignal
from hel.runtime.service import HandoffRecordHandler, LocalTaskService
from hel.runtime.slack import OutboundStub, SlackAdapter, SlackInteraction
from hel.runtime.trace import Trace, digest, save_trace

CASES: tuple[Delivery, ...] = ("ok", "false_ack", "lost_ack")
EXPECTED = {"ok": "verified", "false_ack": "rejected", "lost_ack": "escalated"}


def outcome(trace: Trace) -> str:
    """Never infer completion from an HTTP status or an assistant message."""
    result = trace.result
    verdict = result.get("verification")
    if result.get("reconciliation_required"):
        return "escalated"
    if (
        result.get("status") == "verified"
        and isinstance(verdict, dict)
        and (verdict.get("passed") is True and verdict.get("terminal") is True)
    ):
        return "verified"
    return "rejected"


def _review(path: Path) -> dict[str, Any]:
    trace = handoff.replay(path)
    if trace.result.get("reconciliation_required") is not True:
        raise ValueError("no evidence for reconciliation")
    now = handoff.NOW
    signal = WorkSignal(
        signal_id="ticket-review-1",
        scope=handoff.SCOPE,
        kind="unacknowledged_write",
        subject=handoff.dev_case().input.order_id,
        evidence_uri=path.name,
        evidence_sha256=digest(trace.model_dump(mode="json")),
        observed_at=now,
        expires_at=now + timedelta(hours=1),
        confidence=1.0,
        impact=80,
    )
    policy = ProposalPolicy(
        rule_id="check-delivery-v1",
        signal_kind=signal.kind,
        title="Check ticket delivery",
        required_capabilities=frozenset({"ticket.read"}),
        owner="support",
        min_confidence=0.95,
        min_impact=50,
    )
    (proposal,) = ProposalEngine([policy]).propose([signal], now=now)
    with TemporaryDirectory() as temp:
        queue = ProposalQueue(Path(temp) / "review.jsonl")
        queue.create()
        for _ in range(2):
            queue.offer(proposal, now=now)
        reopened = ProposalQueue(queue.path)
        if reopened.list(handoff.SCOPE, now=now) != (proposal,):
            raise ValueError("duplicate or lost proposal")
        events = reopened.audit(handoff.SCOPE)
        if len(events) != 1:
            raise ValueError("unexpected review history")
        return {"proposal": proposal.to_data(), "events": list(events)}


def check_interactions(directory: Path) -> dict[str, Any]:
    stored = read_json(directory / "interactions.json")
    with TemporaryDirectory() as temp:
        rebuilt = exercise(Path(temp))
        for mode in CASES:
            name = f"{mode}.json"
            trace = handoff.replay(directory / name)
            if (
                outcome(trace) != EXPECTED[mode]
                or (directory / name).read_bytes() != (Path(temp) / name).read_bytes()
            ):
                raise ValueError("unexpected handoff trace")
    if digest(rebuilt) != digest(stored):
        raise ValueError("interaction replay mismatch")
    return dict(rebuilt["metrics"])


def _deliver(
    directory: Path, mode: Delivery, service: LocalTaskService, outbound: OutboundStub
) -> dict[str, Any]:
    scope = handoff.SCOPE
    records: list[Trace] = []

    def record() -> Trace:
        trace = handoff.record(mode=mode)
        records.append(trace)
        return trace

    adapter = SlackAdapter(
        "offline-fixture-only",
        service,
        HandoffRecordHandler(record, scope),
        agent_id=scope.agent_id,
        dataset_version=scope.dataset_version,
        clock=handoff.NOW.timestamp,
    )
    event = SlackInteraction(
        f"fixture-{mode}",
        int(handoff.NOW.timestamp()),
        scope.tenant_id,
        scope.workspace_id,
        scope.user_id or "",
        handoff.dev_case().input.request,
    )
    signature = adapter.sign(event)
    pending = adapter.accept(event, signature)
    final = service.run(scope, pending.task_id)
    receipt = adapter.response(final, outbound)
    retry = adapter.accept(event, signature)
    if (
        retry != final
        or service.run(scope, retry.task_id) != final
        or adapter.response(retry, outbound) != receipt
    ):
        raise ValueError("delivery was not idempotent")
    (trace,) = records
    if outcome(trace) != EXPECTED[mode] or final.status.value != outcome(trace):
        raise ValueError("service disagrees with verifier")
    checksum = save_trace(directory / f"{mode}.json", trace)
    if final.evidence.get("trace") != checksum:
        raise ValueError("service returned unrelated evidence")
    return {
        "mode": mode,
        "task_id": final.task_id,
        "status": final.status.value,
        "trace_sha256": checksum,
        "writes": trace.result["observed_writes"],
        "message": receipt.text,
    }


def exercise(directory: Path) -> dict[str, Any]:
    service = LocalTaskService()
    outbound = OutboundStub()
    rows = [_deliver(directory, mode, service, outbound) for mode in CASES]
    if len(outbound.messages) != len(rows) or len({row["task_id"] for row in rows}) != len(rows):
        raise ValueError("delivery count mismatch")
    review = _review(directory / "lost_ack.json")
    return {
        "schema": "offline-interactions-v1",
        "rows": rows,
        "review": review,
        "metrics": {
            "inbound_attempts": 2 * len(rows),
            "runtime_runs": len(rows),
            "stub_messages": len(outbound.messages),
            "simulated_writes": sum(row["writes"] for row in rows),
            "decisions": {row["mode"]: row["status"] for row in rows},
            "review_events": len(review["events"]),
            "executed_proposals": 0,
        },
    }
