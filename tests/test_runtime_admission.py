"""Regression probes at boundaries between planner, executor and verifier."""

from dataclasses import replace

import pytest

from hel.runtime.loop import Action, ActionReceipt, AgentRuntime, Plan, RunStatus, Verification
from hel.runtime.orders import CAPABILITIES, LIMITS, PLAN, READ


class Driver:
    def __init__(self):
        self.now = 0.0
        self.actions = []
        self.proposal = PLAN
        self.receipt = ActionReceipt("get_order", {"status": "pending"})
        self.verification_time = 0.0

    def plan(self, goal, observations):
        return self.proposal

    def execute(self, action):
        self.actions.append(action)
        return self.receipt

    def verify(self, goal, observations):
        self.now += self.verification_time
        return Verification(True, True, "verified")

    def run(self):
        return AgentRuntime(
            self, self, self, limits=LIMITS, capabilities=CAPABILITIES, clock=lambda: self.now
        ).run("read")


def test_verification_cannot_report_success_after_deadline():
    d = Driver()
    d.verification_time = 31.0
    assert d.run().status is RunStatus.TIMED_OUT


def test_failed_operation_still_records_spend_and_receipt():
    d = Driver()
    d.receipt = replace(d.receipt, success=False, cost_units=1.5)
    result = d.run()
    assert result.status is not RunStatus.VERIFIED
    assert result.cost_units == 1.5
    assert result.observations[-1].receipt == d.receipt


def test_unknown_plan_step_type_refused():
    with pytest.raises((TypeError, ValueError)):
        Plan("read", ("status",), ("read",))


def test_unbounded_action_stops_before_execution():
    d = Driver()
    d.proposal = replace(PLAN, actions=(Action("get_order"),))
    assert d.run().status is RunStatus.BUDGET_EXHAUSTED
    assert not d.actions


def test_plan_and_action_are_detached_from_input():
    args = {"order_id": "1042"}
    action = replace(READ, arguments=args)
    args["order_id"] = "9999"
    assert action.arguments["order_id"] == "1042"


def test_strict_contract_round_trip_and_retry_without_original():
    import json

    from hel.runtime.loop import RuntimeLimits

    assert RuntimeLimits(**json.loads(json.dumps(LIMITS.to_dict()))) == LIMITS
    assert Action(**json.loads(json.dumps(READ.to_dict()))) == READ
    with pytest.raises(TypeError):
        Action(**{"name": "get_order", "extra": True})
    d = Driver()
    d.proposal = replace(PLAN, actions=(replace(READ, retry=True),))
    assert d.run().status is RunStatus.DUPLICATE_ACTION
    assert not d.actions
