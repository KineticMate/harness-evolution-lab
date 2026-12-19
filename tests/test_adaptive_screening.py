"""Regression tests for evidence-led, budgeted adaptive DEV screening."""

from __future__ import annotations

from typing import cast

import pytest

from hel.core.harness import Harness
from hel.core.types import PredictedEffect, Proposal
from hel.dashboard.store import ScreeningAudit
from hel.evaluation.runner import evaluate
from hel.evolution.patcher import Candidate
from hel.evolution.screening import Screening, _adaptive_sample_order, screen


def _candidate(proposal_id: str) -> Candidate:
    return Candidate(
        proposal=Proposal(
            proposal_id=proposal_id,
            base_harness_sha="base",
            mechanism="fixture",
            hypothesis="fixture",
            predicted_effect=PredictedEffect(expected_delta_pp=0, target_failure="fixture"),
            evidence_trace_ids=[],
            edits={"agent.py": "fixture"},
        ),
        harness=cast(Harness, object()),
    )


def _replay(deltas: dict[str, dict[str, int]]):
    def replay(proposal_id: str, task_ids: list[str]) -> dict[str, float]:
        return {
            "success_delta": float(
                sum(deltas[proposal_id].get(task_id, 0) for task_id in task_ids)
            ),
            "safety_delta": 0.0,
            "cost_delta": 0.0,
            "latency_delta_ms": 0.0,
        }

    return replay


def _adaptive_inputs(harness, dev):
    baseline = evaluate(harness, dev)
    order = _adaptive_sample_order(baseline, seed=19)
    bridge = len(order) // 2
    assert len(order) == len(dev.tasks) and bridge > len(order) // 5
    return baseline, order, bridge


def test_adaptive_uses_extra_matched_pairs_and_ignores_proposal_id(harness, dev):
    baseline, order, bridge = _adaptive_inputs(harness, dev)
    extra = order[bridge].task.id

    def run(good_id: str, other_id: str):
        deltas = {
            good_id: {extra: 1},
            other_id: {},
            "worse": {row.task.id: -1 for row in order[: len(order) // 5]},
        }
        return screen(
            Screening("adaptive", keep=1, seed=19),
            [_candidate(good_id), _candidate(other_id), _candidate("worse")],
            dev,
            baseline,
            replay=_replay(deltas),
            extra_pairs=2,
        )

    first, first_audit = run("z-good", "a-other")
    second, second_audit = run("a-good", "z-other")

    assert first == {"z-good"}
    assert second == {"a-good"}
    for audit in (first_audit, second_audit):
        stage = audit["stages"][-1]
        assert stage["cutoff_ties"] == [["a-other", "z-good"]] or stage["cutoff_ties"] == [
            ["a-good", "z-other"]
        ]
        assert stage["extra_task_ids"] == [extra]
        assert stage["extra_candidate_task_pairs"] == 2
        assert not stage["abstained_at_cutoff"]
        # One finalist reaches full DEV. The runner-up is measured on 58+1
        # tasks, while the first-stage loser uses 23.
        assert audit["candidate_task_pairs"] == len(dev.tasks) + bridge + 1 + len(order) // 5
        assert ScreeningAudit.model_validate(audit).stages[-1].extra_task_ids == [extra]


def test_adaptive_abstains_at_an_unresolved_cutoff(harness, dev):
    baseline, order, _ = _adaptive_inputs(harness, dev)
    deltas = {
        "a": {},
        "z": {},
        "worse": {row.task.id: -1 for row in order[: len(order) // 5]},
    }

    kept, audit = screen(
        Screening("adaptive", keep=1, seed=19),
        [_candidate("a"), _candidate("z"), _candidate("worse")],
        dev,
        baseline,
        replay=_replay(deltas),
    )

    assert kept == set()
    stage = audit["stages"][-1]
    assert stage["cutoff_ties"] == [["a", "z"]]
    assert stage["abstained_at_cutoff"]
    assert audit["candidate_task_pairs"] == 2 * (len(order) // 2) + len(order) // 5


def test_adaptive_accumulates_tie_break_tasks_and_audits_failures(harness, dev):
    baseline, order, bridge = _adaptive_inputs(harness, dev)
    first_extra, second_extra = order[bridge].task.id, order[bridge + 1].task.id
    deltas = {
        # The first extra task keeps the tie.  The final profile must retain
        # that evidence when the second task resolves it.
        "a": {first_extra: 1},
        "z": {first_extra: 1, second_extra: 1},
        "worse": {row.task.id: -1 for row in order[: len(order) // 5]},
    }

    kept, audit = screen(
        Screening("adaptive", keep=1, seed=19),
        [_candidate("a"), _candidate("z"), _candidate("worse")],
        dev,
        baseline,
        replay=_replay(deltas),
        extra_pairs=4,
    )

    assert kept == {"z"}
    stage = audit["stages"][-1]
    assert stage["extra_task_ids"] == [first_extra, second_extra]
    assert stage["extra_candidate_task_pairs"] == 4
    assert not stage["abstained_at_cutoff"]
    assert stage["failed_tasks"] == sum(not row.score.success for row in order[:bridge])
    assert stage["control_tasks"] + stage["failed_tasks"] == bridge
    assert stage["families"] == len({row.task.family_id for row in order[:bridge]})
    assert stage["resolved_objective_scores"]["a"]["success_delta"] == 1
    assert stage["resolved_objective_scores"]["z"]["success_delta"] == 2


def test_adaptive_rejects_wrong_goal_or_negative_tie_budget():
    with pytest.raises(ValueError, match="quality"):
        Screening("adaptive", objective="cost")
    with pytest.raises(ValueError, match="nonnegative"):
        screen(Screening("adaptive"), [], cast(object, object()), [], extra_pairs=-1)


def test_oversized_tie_budget_stays_inside_next_bridge(harness, dev):
    baseline, order, bridge = _adaptive_inputs(harness, dev)
    kept, audit = screen(
        Screening("adaptive", keep=1, seed=19),
        [_candidate(pid) for pid in ("a", "b", "c")],
        dev,
        baseline,
        replay=lambda pid, ids: 0,
        extra_pairs=1000,
    )
    assert not kept
    assert audit["candidate_task_pairs"] == 3 * bridge
    assert audit["stages"][0]["abstained_at_cutoff"]
