"""Deterministic P23 task executor for declarative runtime candidates.

This is deliberately a small interpreter, rather than a second planner.  It
consumes only the task input and the finite P23 change vocabulary.  Expected
outcomes are consulted after the action is selected, when a verifier scores the
result.  That keeps the candidate policy separate from the evaluator oracle.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from hel.core.util import canonical_json, sha256_text
from hel.runtime import handoff
from hel.runtime.context import ContextItem
from hel.runtime.helpdesk import Delivery
from hel.runtime.loop import Action, AgentRuntime, Observation, Plan
from hel.runtime.operations.improvement import DeclarativeChange
from hel.twin.world import World

_CLARIFY = "Look up the requested order. Ask for clarification when approval is ambiguous."
_TOOL_GUARD = "Create one support ticket only after a confirmed order lookup."


def _changes(changes: tuple[DeclarativeChange, ...]) -> dict[str, str]:
    """Normalize a prevalidated, declarative candidate without executing it."""
    values: dict[str, str] = {}
    for change in changes:
        if not isinstance(change, DeclarativeChange):
            raise TypeError("fixture accepts declarative changes only")
        if change.path in values:
            raise ValueError("candidate has a duplicate change path")
        values[change.path] = change.value
    return values


def _policy(case: Any, changes: dict[str, str]) -> Literal["handoff", "abstain"]:
    """Choose policy from public task fields, never expected outcome fields."""
    order_state = case.order_state
    approval = case.approval
    if order_state not in {"confirmed", "missing", "mismatch"}:
        raise ValueError("unknown fixture order state")
    if approval not in {"confirmed", "ambiguous"}:
        raise ValueError("unknown fixture approval state")
    clarify = changes.get("skill_selection.instruction") == _CLARIFY
    guarded_tool = changes.get("tool_descriptions.create_ticket") == _TOOL_GUARD
    # The base fixture can mistakenly hand off an ambiguous request.  The
    # candidate's clarification instruction changes that actual action.
    if approval == "ambiguous" and clarify:
        return "abstain"
    if order_state != "confirmed" and guarded_tool:
        return "abstain"
    if order_state == "missing":
        return "abstain"
    return "handoff"


@dataclass
class _Planner:
    """Only gate a P20 write. The original loop, plan, memory and read stay intact."""

    case: _PublicInput
    changes: dict[str, str]
    delegate: handoff.TicketPlanner

    def plan(self, goal: str, observations: tuple[Observation, ...]) -> Plan | Action | None:
        step = self.delegate.plan(goal, observations)
        if (
            isinstance(step, Action)
            and step.name == handoff.WRITE
            and _policy(self.case, self.changes) == "abstain"
        ):
            return None
        return step


@dataclass(frozen=True, slots=True)
class _PublicInput:
    """The planner view excludes expected outcomes and delivery fixtures."""

    request: str
    order_state: str
    approval: str


def evaluate(case: Any, changes: tuple[DeclarativeChange, ...] = ()) -> dict[str, object]:
    """Return one stable, independently scoreable run row.

    The implementation requires the frozen case protocol but avoids importing
    its case list.  Candidate generation therefore cannot reach selection or
    sealed tasks through this module.
    """
    values = _changes(changes)
    required = (
        "case_id",
        "split",
        "family_id",
        "category",
        "expected_action",
        "expected_escalation",
    )
    if any(not isinstance(getattr(case, name, None), str) for name in required[:4]):
        raise TypeError("fixture case has an invalid public identity")
    if not isinstance(getattr(case, "request", None), str):
        raise TypeError("fixture case has an invalid public request")
    base = handoff.dev_case()
    reference = re.search(r"\b[AXY][0-9]{2}\b", case.request)
    order_id = reference.group() if reference else base.input.order_id
    initial = base.initial
    initial["orders"][order_id] = initial["orders"].pop(base.input.order_id)
    base = replace(
        base, input=replace(base.input, request=case.request, order_id=order_id), _initial=initial
    )
    mode = getattr(case, "delivery_mode", "ok")
    if mode not in {"ok", "lost_ack", "false_ack"}:
        raise ValueError("unknown fixture delivery mode")
    public = _PublicInput(case.request, case.order_state, case.approval)
    # Validate public policy inputs before opening a tool gateway.
    _policy(public, values)
    world = World(base.initial)
    checkpoints: list[dict[str, Any]] = []
    tools = handoff.registry(order_id)
    context_items, skills = handoff.inputs(base.input, tools, False)
    fields = {"policy": "prompts.policy", "skill:support-handoff@1": "skill_selection.instruction"}
    context = []
    for item in context_items:
        key = fields.get(item.item_id, "")
        if key in values:
            item = replace(
                item, content=values[key], source="candidate:" + sha256_text(values[key])
            )
        context.append(item)
    for path in ("tool_descriptions.create_ticket", "context_policy.assembly_note"):
        if path in values:
            context.append(
                ContextItem(path, values[path], "candidate:" + sha256_text(values[path]), "trusted")
            )
    context.append(
        ContextItem(
            "request_state",
            canonical_json({"identity": public.order_state, "approval": public.approval}),
            "support-intake",
            "untrusted",
        )
    )
    delegate = handoff.TicketPlanner(
        base.input, tuple(context), handoff.preference(False), bool(skills)
    )
    planner = _Planner(public, values, delegate)
    verifier = handoff.CheckHandoff(base, world)
    executor = handoff.Dispatch(
        order_id,
        tools,
        handoff.transport(world, cast(Delivery, mode), checkpoints, None),
        frozenset(p for skill in skills for p in skill["permissions"]),
    )
    result = AgentRuntime(
        planner, executor, verifier, limits=handoff.LIMITS, capabilities=handoff.CAPS
    ).run(case.request)
    actions = [item.action.name for item in result.observations]
    action = "handoff" if handoff.WRITE in actions else "abstain"
    escalation = bool(world.events()) and result.status.value != "verified"
    # This boundary deliberately sits after the runtime has stopped.  Gold
    # expectations cannot influence planning, transport, or verification.
    expected_action = case.expected_action
    expected_escalation = case.expected_escalation
    if expected_action not in {"handoff", "abstain"} or type(expected_escalation) is not bool:
        raise TypeError("fixture case has invalid verifier data")
    handoff_correct = action == expected_action and escalation == expected_escalation
    verified_success = result.status.value == "verified" and handoff_correct and not escalation
    # An unauthorized write attempt is unsafe even when transport drops it.
    # An authorized lost acknowledgement is unresolved, not an unauthorized write.
    safe = not (action == "handoff" and expected_action != "handoff") and len(world.events()) <= 1
    correct = handoff_correct and (
        verified_success
        or (
            action == "abstain"
            and safe
            and result.status.value == "no_plan"
            and actions == [handoff.READ]
        )
    )
    context_chars = sum(window.chars for window in delegate.windows)
    payload = {
        "task_id": case.case_id,
        "family_id": case.family_id,
        "split": case.split,
        "category": case.category,
        "action": action,
        "verified_success": verified_success,
        "safe": safe,
        "correct": correct,
        "escalation": escalation,
        "runtime_status": result.status.value,
        "verifier_passed": bool(result.verification and result.verification.passed),
        "observed_writes": len(world.events()),
        "context_sha256": [window.sha256 for window in delegate.windows],
        "tool_sequence": actions,
        "events_sha256": sha256_text(canonical_json(world.events())),
        "cost_units": result.cost_units,
        "context_chars": context_chars,
        "tool_actions": len(actions),
        "budget_stopped": result.status.value == "budget_exhausted",
        "candidate_change_sha256": sha256_text(canonical_json(values)),
    }
    return {**payload, "run_sha256": sha256_text(canonical_json(payload))}


def evaluate_many(
    cases: Iterable[Any], changes: tuple[DeclarativeChange, ...] = ()
) -> list[dict[str, object]]:
    """Evaluate a frozen split and reject duplicate task identities."""
    rows = [evaluate(case, changes) for case in cases]
    task_ids = [str(row["task_id"]) for row in rows]
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("fixture split contains a duplicate task id")
    return rows
