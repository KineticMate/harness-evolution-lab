from copy import deepcopy

import pytest

from hel.runtime.operations.health import replay_study, run_study


def test_health_report_covers_required_terminal_states_and_health_data() -> None:
    report = run_study()
    assert [row["status"] for row in report["runs"]] == ["verified", "rejected", "escalated"]
    assert report["health"] == {
        "task_count": 3,
        "status_counts": {"escalated": 1, "rejected": 1, "verified": 1},
        "error_class_counts": {"reconciliation_required": 1, "verifier_rejected": 1},
        "max_queue_age_ms": 7,
        "verifier_failure_count": 2,
        "reconciliation_count": 1,
        "budget_stop_count": 0,
        "simulated_writes": 2,
        "providers": [],
        "external_deliveries": 0,
    }
    drill = report["rollback_and_recovery"]
    assert drill["cancelled_pending"]["handler_calls"] == 0
    assert drill["recovery"]["same_request_identity"] is True
    assert drill["recovery"]["recovered_handler_calls"] == 1
    rollback = drill["routing_rollback"]
    assert rollback["failed_status"] == "rejected"
    assert rollback["restored_status"] == "verified"
    assert rollback["baseline_sha256"] == rollback["restored_sha256"]
    assert all(row["pending_message"] == "Request accepted and queued." for row in report["runs"])
    assert [row["terminal_message"] for row in report["runs"]] == [
        "Request completed and independently verified.",
        "Work could not be verified.",
        "Request needs review before it can be completed.",
    ]


def test_health_report_replays_and_detects_tampering() -> None:
    report = run_study()
    assert replay_study(report) == report
    tampered = deepcopy(report)
    tampered["health"]["task_count"] = 4
    with pytest.raises(ValueError, match="checksum"):
        replay_study(tampered)


def test_changed_snapshot_cannot_replace_active_route(tmp_path):
    from hel.runtime.operations.health import _restore_route

    snapshot = tmp_path / "prior.json"
    snapshot.write_text('{"version":"altered","handoff_mode":"ok"}')
    active = tmp_path / "active.json"
    active.write_text("unchanged")
    with pytest.raises(ValueError, match="snapshot changed"):
        _restore_route(snapshot, active, "a" * 64)
    assert active.read_text() == "unchanged"
