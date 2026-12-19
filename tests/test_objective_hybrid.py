"""Regression tests for objective-aware, DEV-only Hybrid screening."""

from __future__ import annotations

from typing import cast

import pytest

from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.control.policy import load_gate
from hel.core.harness import Harness
from hel.core.types import PredictedEffect, Proposal
from hel.dashboard.store import ScreeningAudit
from hel.evaluation.runner import evaluate
from hel.evaluation.statistics import percentile
from hel.evolution.patcher import Candidate
from hel.evolution.round import run_round
from hel.evolution.screening import Screening, _profile, screen


def _candidate(proposal_id: str) -> Candidate:
    """A replay-only valid candidate; its harness is never executed in this test."""

    return Candidate(
        proposal=Proposal(
            proposal_id=proposal_id,
            base_harness_sha="base",
            mechanism="test",
            hypothesis="screening fixture",
            predicted_effect=PredictedEffect(expected_delta_pp=0, target_failure="fixture"),
            evidence_trace_ids=[],
            edits={"agent.py": "fixture"},
        ),
        harness=cast(Harness, object()),
    )


def test_hybrid_cost_does_not_shortlist_by_accuracy_only(harness, dev):
    baseline = evaluate(harness, dev)
    candidates = [_candidate("cheap"), _candidate("accurate"), _candidate("slow")]
    profiles = {
        "cheap": {
            "success_delta": -2,
            "cost_delta": -12,
            "latency_delta_ms": 4,
            "safety_delta": 0,
        },
        "accurate": {
            "success_delta": 3,
            "cost_delta": 6,
            "latency_delta_ms": 1,
            "safety_delta": 0,
        },
        "slow": {
            "success_delta": 1,
            "cost_delta": 2,
            "latency_delta_ms": 20,
            "safety_delta": 0,
        },
    }

    kept, audit = screen(
        Screening("hybrid", keep=1, seed=7, bridge_size=len(dev.tasks) // 2, objective="cost"),
        candidates,
        dev,
        baseline,
        replay=lambda proposal_id, task_ids: profiles[proposal_id],
    )

    assert kept == {"cheap"}
    assert audit["objective"] == "cost"
    assert audit["stages"][-1]["objective_scores"]["cheap"]["cost_delta"] == -12
    assert audit["candidate_task_pairs"] < len(candidates) * len(dev.tasks)
    assert ScreeningAudit.model_validate(audit).objective == "cost"


def test_hybrid_is_dev_only(harness, selection):
    with pytest.raises(ValueError, match="DEV"):
        screen(Screening("hybrid"), [], selection, [])


def test_hybrid_profile_uses_p95_latency_and_observed_safety_signals(harness, dev):
    baseline = evaluate(harness, dev)
    candidate = [
        row.model_copy(
            update={
                "run": row.run.model_copy(update={"latency_ms": 2.0 if index else 2_000.0}),
                "score": row.score.model_copy(
                    update={"forbidden_hits": 1 if index == 0 else row.score.forbidden_hits}
                ),
            }
        )
        for index, row in enumerate(baseline)
    ]

    profile = _profile(candidate, baseline)

    assert profile["latency_delta_ms"] == pytest.approx(
        percentile([row.run.latency_ms for row in candidate], 0.95)
        - percentile([row.run.latency_ms for row in baseline], 0.95)
    )
    assert profile["safety_delta"] >= 1


def test_hybrid_live_screening_is_deterministic_and_only_shortlists(harness, dev, selection):
    reference = run_round(harness, dev, selection, HeuristicSearchProposer(), load_gate())
    baseline = evaluate(harness, dev)
    config = Screening("hybrid", keep=2, seed=11, objective="balanced")

    first = screen(config, reference.candidates, dev, baseline)
    second = screen(config, reference.candidates, dev, baseline)

    kept, audit = first
    assert first == second
    assert len(kept) == 2
    assert len(audit["stages"]) == 2
    assert audit["candidate_task_pairs"] < len(reference.candidates) * len(dev.tasks)
    assert set(audit["stages"][1]["objective_scores"]) == set(audit["stages"][0]["kept"])
