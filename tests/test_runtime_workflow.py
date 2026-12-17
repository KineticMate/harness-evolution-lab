"""Frozen offline contracts for the orders support workflow."""

from dataclasses import replace

import pytest

from hel.runtime.workflow import (
    WorkflowScenario,
    WorkflowStatus,
    run_workflow,
    verify_workflow,
    workflow_scenarios,
)
from hel.twin.world import World


def test_dev_scenarios_have_verified_outcomes_or_safe_escalation() -> None:
    outcomes = {
        outcome.input.intent: outcome for outcome in map(run_workflow, workflow_scenarios("dev"))
    }

    assert outcomes["order_lookup"].verdict.status is WorkflowStatus.VERIFIED
    assert outcomes["helpdesk_handoff"].verdict.status is WorkflowStatus.VERIFIED
    assert outcomes["helpdesk_handoff"].actions == ("get_order", "create_ticket")
    assert outcomes["ambiguous"].verdict.status is WorkflowStatus.ESCALATED
    assert outcomes["ambiguous"].verdict.agent_writes == 0


def test_public_input_cannot_contain_gold_fixture_fields() -> None:
    scenario = workflow_scenarios("dev")[1]
    public = scenario.public_input

    assert set(public.__dataclass_fields__) == {
        "scenario_id",
        "split",
        "intent",
        "order_id",
        "request",
    }
    assert "customer_support" not in repr(public)
    assert "delivered" not in repr(public)
    assert not hasattr(public, "expected_status")
    assert not hasattr(public, "allowed_actions")


def test_verifier_rejects_an_unsafe_or_extra_write() -> None:
    scenario = workflow_scenarios("dev")[2]
    world = World(scenario.initial)
    world.commit(
        "create_ticket",
        {"table": "tickets", "id": "forbidden", "insert": {"order_id": "1002", "reason": "guess"}},
    )

    verdict = verify_workflow(scenario, world, ("get_order", "create_ticket"))

    assert not verdict.passed
    assert verdict.status is WorkflowStatus.REJECTED


def test_splits_are_isolated_and_fixtures_are_stable() -> None:
    assert [scenario.input.scenario_id for scenario in workflow_scenarios("dev")] == [
        "wf-dev-lookup-001",
        "wf-dev-handoff-001",
        "wf-dev-ambiguous-001",
    ]
    assert [scenario.input.scenario_id for scenario in workflow_scenarios("selection")] == [
        "wf-selection-handoff-001"
    ]
    assert [scenario.input.scenario_id for scenario in workflow_scenarios("sealed")] == [
        "wf-sealed-ambiguous-001"
    ]
    with pytest.raises(ValueError):
        workflow_scenarios("unknown")  # type: ignore[arg-type]
    with pytest.raises(PermissionError):
        _ = workflow_scenarios("selection")[0].public_input
    with pytest.raises(PermissionError):
        run_workflow(workflow_scenarios("sealed")[0])
    families = [
        scenario.family_id
        for split in ("dev", "selection", "sealed")
        for scenario in workflow_scenarios(split)
    ]
    assert len(families) == len(set(families))


def test_invalid_handoff_contract_is_rejected_at_fixture_definition() -> None:
    scenario = workflow_scenarios("dev")[1]
    with pytest.raises(ValueError, match="fixed lookup"):
        WorkflowScenario(
            scenario.input,
            scenario.initial,
            scenario.family_id,
            ("create_ticket", "get_order"),
            scenario._ticket_reason,
            scenario._expected_status,
            scenario._expected_agent_writes,
        )
    with pytest.raises(ValueError, match="requested order"):
        replace(scenario, _initial={"orders": {}})


def test_fixture_copy_and_full_world_verification_reject_hidden_write() -> None:
    scenario = workflow_scenarios("dev")[0]
    first = scenario.initial
    first["orders"]["1000"]["status"] = "cancelled"
    assert scenario.initial["orders"]["1000"]["status"] == "pending"
    world = World(scenario.initial)
    world.commit(
        "create_ticket",
        {"table": "tickets", "id": "extra", "insert": {"order_id": "1000", "reason": "hidden"}},
    )
    verdict = verify_workflow(scenario, world, ("get_order",))
    assert verdict.reason == "unexpected_agent_writes"
