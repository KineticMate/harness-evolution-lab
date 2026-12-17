"""Deterministic local service demonstration and health snapshot.

This module deliberately exercises the public service and signed-adapter
boundaries.  It has no provider credentials, network transport, or durable
queue.  The recovery drill therefore records the boundary of the current
in-process implementation instead of claiming restart durability.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from hel.core.util import canonical_json, read_json, sha256_text, write_json
from hel.runtime import handoff
from hel.runtime.service import HandoffRecordHandler, LocalTaskService, TaskStatus
from hel.runtime.slack import OutboundStub, SlackAdapter, SlackInteraction
from hel.runtime.trace import Trace

Mode = Literal["ok", "false_ack", "lost_ack"]
MODES: tuple[Mode, ...] = ("ok", "false_ack", "lost_ack")
EXPECTED: dict[Mode, TaskStatus] = {
    "ok": TaskStatus.VERIFIED,
    "false_ack": TaskStatus.REJECTED,
    "lost_ack": TaskStatus.ESCALATED,
}
SCHEMA = "runtime-health-v1"


@dataclass(frozen=True, slots=True)
class _Run:
    mode: Mode
    status: TaskStatus
    trace_sha256: str
    writes: int
    verifier_passed: bool
    received_at_ms: int
    started_at_ms: int
    queue_age_ms: int
    pending_message: str
    terminal_message: str
    budget_stopped: bool
    error_class: str | None

    def data(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "status": self.status.value,
            "trace_sha256": self.trace_sha256,
            "writes": self.writes,
            "verifier_passed": self.verifier_passed,
            "received_at_ms": self.received_at_ms,
            "started_at_ms": self.started_at_ms,
            "queue_age_ms": self.queue_age_ms,
            "pending_message": self.pending_message,
            "terminal_message": self.terminal_message,
            "budget_stopped": self.budget_stopped,
            "error_class": self.error_class,
        }


def _adapter(service: LocalTaskService, record: Callable[[], Trace]) -> SlackAdapter:
    scope = handoff.SCOPE
    return SlackAdapter(
        "health-fixture-secret",
        service,
        HandoffRecordHandler(record, scope),
        agent_id=scope.agent_id,
        dataset_version=scope.dataset_version,
        clock=handoff.NOW.timestamp,
    )


def _interaction(event_id: str) -> SlackInteraction:
    scope = handoff.SCOPE
    return SlackInteraction(
        event_id,
        int(handoff.NOW.timestamp()),
        scope.tenant_id,
        scope.workspace_id,
        scope.user_id or "fixture-user",
        handoff.dev_case().input.request,
    )


def _classify(trace: Trace) -> str | None:
    if trace.result.get("reconciliation_required") is True:
        return "reconciliation_required"
    if trace.result.get("status") == "rejected":
        return "verifier_rejected"
    return None


def _run_mode(service: LocalTaskService, outbound: OutboundStub, mode: Mode) -> _Run:
    traces: list[Trace] = []

    def record() -> Trace:
        trace = handoff.record(mode=mode)
        traces.append(trace)
        return trace

    adapter = _adapter(service, record)
    interaction = _interaction(f"health-{mode}")
    received_at_ms = interaction.timestamp * 1_000
    started_at_ms = received_at_ms + 7
    pending = adapter.accept(interaction, adapter.sign(interaction))
    pending_message = adapter.response(pending, outbound).text
    if pending_message != "Request accepted and queued.":
        raise ValueError("pending status was not rendered")
    final = service.run(handoff.SCOPE, pending.task_id)
    terminal_message = adapter.response(final, outbound).text
    if final.status is not EXPECTED[mode] or len(traces) != 1:
        raise ValueError("service demonstration diverged")
    (trace,) = traces
    verification = trace.result.get("verification")
    passed = isinstance(verification, dict) and verification.get("passed") is True
    return _Run(
        mode,
        final.status,
        sha256_text(canonical_json(trace.model_dump(mode="json"))),
        int(trace.result["observed_writes"]),
        passed,
        received_at_ms,
        started_at_ms,
        started_at_ms - received_at_ms,
        pending_message,
        terminal_message,
        trace.result.get("status") == "budget_exhausted",
        _classify(trace),
    )


@dataclass(frozen=True, slots=True)
class _RoutingConfig:
    """Versioned declarative local routing used by the rollback drill."""

    version: str
    handoff_mode: Mode

    @property
    def sha256(self) -> str:
        return sha256_text(
            canonical_json({"version": self.version, "handoff_mode": self.handoff_mode})
        )


def _restore_route(snapshot: Path, active: Path, expected: str) -> _RoutingConfig:
    payload = read_json(snapshot)
    if sha256_text(canonical_json(payload)) != expected:
        raise ValueError("routing snapshot changed")
    staging = active.with_suffix(".tmp")
    write_json(staging, payload)
    staging.replace(active)
    return _RoutingConfig(**read_json(active))


def _routing_rollback() -> dict[str, object]:
    """Restore the known-good route after a bad route on a fresh world."""
    base = _RoutingConfig("routing-v1", "ok")
    faulty = _RoutingConfig("routing-v1-faulty", "false_ack")

    def execute(config: _RoutingConfig, event_id: str) -> tuple[TaskStatus, Trace]:
        captured: list[Trace] = []
        service = LocalTaskService()
        adapter = _adapter(
            service,
            lambda: _capture(captured, handoff.record(mode=config.handoff_mode)),
        )
        event = _interaction(event_id)
        pending = adapter.accept(event, adapter.sign(event))
        result = service.run(handoff.SCOPE, pending.task_id)
        if len(captured) != 1:
            raise ValueError("routing drill did not record one trace")
        return result.status, captured[0]

    with TemporaryDirectory() as temp:
        active = Path(temp) / "active.json"
        snapshot = Path(temp) / "prior.json"
        write_json(active, asdict(base))
        write_json(snapshot, read_json(active))
        write_json(active, asdict(faulty))
        failed_status, failed = execute(_RoutingConfig(**read_json(active)), "health-route-faulty")
        if failed_status is not TaskStatus.REJECTED or failed.result["observed_writes"] != 0:
            raise ValueError("faulty route did not fail cleanly")
        current = _restore_route(snapshot, active, base.sha256)
    restored_status, restored = execute(current, "health-route-restored")
    if restored_status is not TaskStatus.VERIFIED or current.sha256 != base.sha256:
        raise ValueError("routing configuration did not restore")
    return {
        "baseline_sha256": base.sha256,
        "faulty_sha256": faulty.sha256,
        "restored_sha256": current.sha256,
        "failed_status": failed_status.value,
        "failed_trace_sha256": sha256_text(canonical_json(failed.model_dump(mode="json"))),
        "restored_status": restored_status.value,
        "restored_trace_sha256": sha256_text(canonical_json(restored.model_dump(mode="json"))),
        "fresh_world": True,
    }


def _rollback_and_recovery() -> dict[str, object]:
    """Cancel an unstarted local task, then recover a separate unstarted retry.

    The process-local service owns no durable journal.  Recovery is safe only
    because the abandoned task was pending and therefore its handler never ran.
    """
    scope = handoff.SCOPE
    cancelled_calls: list[Trace] = []
    old_service = LocalTaskService()
    cancelled_adapter = _adapter(
        old_service,
        lambda: _capture(cancelled_calls, handoff.record()),
    )
    cancelled_event = _interaction("health-rollback")
    pending = cancelled_adapter.accept(cancelled_event, cancelled_adapter.sign(cancelled_event))
    rolled_back = old_service.cancel(scope, pending.task_id)
    if rolled_back.status is not TaskStatus.CANCELLED or cancelled_calls:
        raise ValueError("unstarted rollback was unsafe")

    abandoned_calls: list[Trace] = []
    abandoned_service = LocalTaskService()
    abandoned_adapter = _adapter(
        abandoned_service,
        lambda: _capture(abandoned_calls, handoff.record()),
    )
    retry_event = _interaction("health-recovery")
    abandoned = abandoned_adapter.accept(retry_event, abandoned_adapter.sign(retry_event))
    if abandoned_calls:
        raise ValueError("recovery source already ran")

    recovered_calls: list[Trace] = []
    recovered_service = LocalTaskService()
    recovered_adapter = _adapter(
        recovered_service,
        lambda: _capture(recovered_calls, handoff.record()),
    )
    recovered_pending = recovered_adapter.accept(retry_event, recovered_adapter.sign(retry_event))
    recovered = recovered_service.run(scope, recovered_pending.task_id)
    if (
        recovered.status is not TaskStatus.VERIFIED
        or abandoned.task_id != recovered_pending.task_id
        or len(recovered_calls) != 1
    ):
        raise ValueError("pending recovery was unsafe")
    return {
        "cancelled_pending": {
            "task_id": pending.task_id,
            "status": rolled_back.status.value,
            "handler_calls": len(cancelled_calls),
            "writes": 0,
        },
        "recovery": {
            "task_id": recovered_pending.task_id,
            "same_request_identity": abandoned.task_id == recovered_pending.task_id,
            "abandoned_handler_calls": len(abandoned_calls),
            "recovered_handler_calls": len(recovered_calls),
            "status": recovered.status.value,
            "writes": int(recovered_calls[0].result["observed_writes"]),
            "durability": "source retry after unstarted in-process task only",
        },
        "routing_rollback": _routing_rollback(),
    }


def _capture(target: list[Trace], trace: Trace) -> Trace:
    target.append(trace)
    return trace


def _health(runs: list[_Run]) -> dict[str, object]:
    classes = Counter(run.error_class for run in runs if run.error_class is not None)
    return {
        "task_count": len(runs),
        "status_counts": dict(sorted(Counter(run.status.value for run in runs).items())),
        "error_class_counts": dict(sorted(classes.items())),
        "max_queue_age_ms": max(run.queue_age_ms for run in runs),
        "verifier_failure_count": sum(not run.verifier_passed for run in runs),
        "reconciliation_count": sum(run.status is TaskStatus.ESCALATED for run in runs),
        "budget_stop_count": sum(run.budget_stopped for run in runs),
        "simulated_writes": sum(run.writes for run in runs),
        "providers": [],
        "external_deliveries": 0,
    }


def run_study() -> dict[str, object]:
    """Run the three required terminal states and local recovery boundaries."""
    service = LocalTaskService()
    outbound = OutboundStub()
    runs = [_run_mode(service, outbound, mode) for mode in MODES]
    report = {
        "schema": SCHEMA,
        "environment": "local in-process deterministic fixtures",
        "runs": [run.data() for run in runs],
        "health": _health(runs),
        "rollback_and_recovery": _rollback_and_recovery(),
        "operational_limits": [
            "No HTTP server, provider credentials, or external Slack transport.",
            "Task idempotency is process-local.",
            "Recovery is only demonstrated before a handler begins.",
            "An unmatched write is escalated for review, not rolled back automatically.",
        ],
    }
    return {**report, "sha256": sha256_text(canonical_json(report))}


def replay_study(report: dict[str, object]) -> dict[str, object]:
    """Verify report integrity and rerun every local scenario."""
    if not isinstance(report, dict):
        raise TypeError("health report must be a dictionary")
    body = {key: value for key, value in report.items() if key != "sha256"}
    if report.get("sha256") != sha256_text(canonical_json(body)):
        raise ValueError("health report checksum mismatch")
    expected = run_study()
    if report != expected:
        raise ValueError("health report replay diverged")
    return expected
