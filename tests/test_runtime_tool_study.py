"""P18 fixture evidence uses only explicitly reviewed offline boundaries."""

from __future__ import annotations

from copy import deepcopy

import pytest

from hel.runtime.tool_study import (
    HARBOR_SCOPE,
    ORDERS_SCOPE,
    HarborFixture,
    OrdersFixture,
    _harbor_registry,
    _orders_registry,
    replay_study,
    run_study,
)
from hel.runtime.tools import PlanStatus, ToolCall, ToolPlanRunner, ToolRefused


def test_orders_plan_uses_two_tools_and_proves_final_state() -> None:
    report = run_study()["orders"]
    assert report["result"] == PlanStatus.VERIFIED.value
    assert report["steps"] == ["get_order", "cancel_order"]
    assert report["receipt_statuses"] == ["success", "success"]
    assert report["independent_final_state_verified"]
    assert report["events"][0]["operation"] == "cancel_order"


def test_unknown_environment_is_refused_without_fixture_call() -> None:
    fixture = OrdersFixture.pending()
    call = ToolCall("host_shell", "v1", ORDERS_SCOPE, "host.shell", {})
    result = ToolPlanRunner(_orders_registry(), fixture).run(())
    assert result.status is PlanStatus.REFUSED
    with pytest.raises(ToolRefused):
        _orders_registry().validate(call)
    assert fixture.calls == []


def test_wrong_order_identifier_is_not_silently_substituted() -> None:
    fixture = OrdersFixture.pending()
    call = ToolCall(
        "get_order",
        "orders-v1",
        ORDERS_SCOPE,
        "orders.read",
        {"order_id": "9999"},
    )
    with pytest.raises(RuntimeError, match="order"):
        fixture.invoke(call)
    assert fixture.calls == []


def test_harbor_unknown_environment_is_refused_without_host_fallback() -> None:
    fixture = HarborFixture([], [])
    call = ToolCall(
        "harbor_node",
        "harbor-v1",
        HARBOR_SCOPE,
        "harbor.trusted.node",
        {"task_id": "hello-hitch"},
    )
    with pytest.raises(ToolRefused):
        _harbor_registry().validate(call)
    assert fixture.calls == []


def test_orders_fixture_replay_and_harbor_verifier_evidence_are_stable() -> None:
    report = run_study()
    assert replay_study(report) == report
    harbor = report["harbor"]
    assert harbor["independent_final_state_verified"]
    assert [row["runtime"] for row in harbor["runs"]] == ["python", "shell"]
    assert len({row["artifact_sha256"] for row in harbor["runs"]}) == 1
    assert report["orders"]["duplicate_write_prevented"]


def test_tampered_study_record_is_rejected() -> None:
    report = run_study()
    tampered = deepcopy(report)
    tampered["orders"]["final_state"]["orders"]["1042"]["status"] = "pending"
    with pytest.raises(ValueError, match="checksum"):
        replay_study(tampered)
