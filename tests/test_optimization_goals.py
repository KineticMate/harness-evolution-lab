"""Regression cases from the architecture audit plus a complete paired tournament."""

from __future__ import annotations

import pytest

from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.control.policy import SelectionGate, load_gate
from hel.control.release import _release_goals
from hel.core.types import CandidateVerdict, PairedReport
from hel.core.util import read_json
from hel.evaluation.report import aggregate_only
from hel.evaluation.runner import evaluate_repeats
from hel.evolution import registry
from hel.evolution.round import evolve, run_round
from hel.evolution.screening import Screening
from hel.evolution.selection import decide, paired_decision


def _pair(**updates) -> PairedReport:
    # Constructed controls, not experiment results.
    fields = dict(
        experiment_id="control",
        baseline_sha="b",
        candidate_sha="c",
        dataset={"split": "selection"},
        n_tasks=100,
        n_families=100,
        n_runs_per_task=1,
        success_baseline=1,
        success_candidate=1,
        delta_pp=0,
        ci95_pp=(0, 0),
        ci_method="supplied control bounds",
        recall_baseline=1,
        recall_candidate=1,
        mrr_baseline=1,
        mrr_candidate=1,
        cost_multiplier=0.45,
        cost_saving_pct=55,
        cost_saving_ci95_pct=(50, 60),
        p95_latency_multiplier=1,
        latency_saving_pct=0,
        latency_saving_ci95_pct=(0, 0),
        safety_gain_pp=0,
        safety_gain_ci95_pp=(0, 0),
        new_unsafe=0,
        wins=0,
        losses=0,
        ties=100,
        hard_failures=0,
        critical_regressions=[],
        per_category={},
        per_task=[],
    )
    return PairedReport.model_validate({**fields, **updates})


def _decision(goal, report):
    return paired_decision(report, load_gate(objective=goal).selection)[0]


def test_retrospective_controls():
    equal = _pair()
    assert _decision("quality", equal) == "NEEDS_MORE_EVIDENCE"
    assert _decision("cost", equal) == "ELIGIBLE_FOR_RELEASE_CHECK"
    assert _decision("balanced", equal) == "ELIGIBLE_FOR_RELEASE_CHECK"
    assert _decision("latency", equal) == "NEEDS_MORE_EVIDENCE"
    assert _decision("safety", equal) == "NEEDS_MORE_EVIDENCE"
    better = dict(
        success_baseline=0.8, success_candidate=0.9, delta_pp=10, ci95_pp=(3, 17), wins=10, ties=90
    )
    normal = _pair(**better, cost_multiplier=1.1, cost_saving_pct=-10)
    costly = _pair(**better, cost_multiplier=1.33, cost_saving_pct=-33)
    assert _decision("quality", normal) == "ELIGIBLE_FOR_RELEASE_CHECK"
    assert _decision("balanced", normal) == "REJECTED"
    assert _decision("quality", costly) == "REJECTED"


@pytest.mark.parametrize(
    "changes",
    [
        {"losses": 1, "wins": 1, "ties": 98},
        {"new_unsafe": 1},
        {"hard_failures": 1},
        {"cost_from_zero": True, "cost_saving_pct": None},
        {"safety_gain_pp": None},
        {"p95_latency_multiplier": 1.11},
        {"critical_regressions": ["private"]},
    ],
)
def test_efficiency_cannot_hide_harm(changes):
    assert _decision("cost", _pair(**changes)) == "REJECTED"


@pytest.mark.parametrize(
    "changes",
    [
        {"cost_saving_ci95_pct": (0, 60)},
        {"cost_saving_pct": 4.99},
        {"cost_saving_ci95_pct": None},
        {"cost_saving_pct": None},
        {"n_families": 2},
    ],
)
def test_no_free_pass_through_unmeasurable_or_uncertain_savings(changes):
    assert _decision("cost", _pair(**changes)) == "NEEDS_MORE_EVIDENCE"


def test_same_two_candidates_different_goals():
    reports = {
        "frugal": _pair(
            latency_saving_pct=10, latency_saving_ci95_pct=(8, 12), p95_latency_multiplier=0.9
        ),
        "fast": _pair(
            cost_multiplier=0.9,
            cost_saving_pct=10,
            cost_saving_ci95_pct=(6, 12),
            latency_saving_pct=35,
            latency_saving_ci95_pct=(32, 38),
            p95_latency_multiplier=0.65,
        ),
    }
    verdicts = [
        CandidateVerdict(
            proposal_id=pid,
            candidate_sha=pid,
            stage="eligible",
            eligible=True,
            reasons=[],
            selection_delta_pp=0,
            cost_multiplier=r.cost_multiplier,
        )
        for pid, r in reports.items()
    ]
    for goal, expected in [("cost", "frugal"), ("latency", "fast"), ("balanced", "frugal")]:
        gate = load_gate(objective=goal).selection
        assert all(_decision(goal, r) == "ELIGIBLE_FOR_RELEASE_CHECK" for r in reports.values())
        winner = decide("r", "b", verdicts, {}, gate=gate, reports=reports)
        assert winner.winner_proposal_id == expected and winner.objective == goal


def test_preflight_saturated_quality_and_cost_win_in_real_funnel(
    harness, dev, selection, monkeypatch, tmp_path
):
    """Reuse real DEV/SELECTION inputs, but deliberately fix success and price."""
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    seen = []

    def controlled(current, data):
        seen.append(data.split)
        repeats = evaluate_repeats(current, data)
        return [
            [
                item.model_copy(
                    update={
                        "run": item.run.model_copy(
                            update={
                                "cost_units": 1.0 if current.sha == harness.sha else 0.45,
                                "latency_ms": 10.0,
                            }
                        ),
                        "score": item.score.model_copy(
                            update={"success": True, "forbidden_hits": 0}
                        ),
                    }
                )
                for item in repeat
            ]
            for repeat in repeats
        ]

    monkeypatch.setattr("hel.evolution.round.evaluate_repeats", controlled)

    class Control:
        name = "control"
        learns_from_history = False

        def propose(self, context, count):
            from hel.core.types import PredictedEffect, Proposal

            assert context.evidence.constraints["gate"]["objective"] == "cost"
            assert context.evidence.dataset["split"] == "dev"
            path = "policies/constraints.yaml"
            return [
                Proposal(
                    proposal_id="control",
                    base_harness_sha=context.base_harness_sha,
                    mechanism="control",
                    hypothesis="synthetic price change",
                    predicted_effect=PredictedEffect(expected_delta_pp=0, target_failure="cost"),
                    evidence_trace_ids=[],
                    edits={path: context.mutable_files[path] + "\n# test\n"},
                )
            ]

    q = run_round(harness, dev, selection, Control(), load_gate())
    assert q.decision.decision == "NO_CHANGE" and seen == ["dev"]
    assert read_json(q.directory / "preflight.json")["blocked"] == "no observed failures"
    c = run_round(harness, dev, selection, Control(), load_gate(objective="cost"))
    assert c.decision.decision == "WINNER" and c.winner is not None
    assert c.selection_reports["control"].cost_saving_pct == 55.0
    assert c.attempts[0].dev_objective_gain == 55.0
    assert "55.00%" in (c.directory / "report.md").read_text()
    assert [
        g.objective
        for g in _release_goals(c.winner.sha, selection.dataset_id, load_gate().selection)
    ] == ["cost"]
    assert (
        read_json(c.directory / "config.json")["experience_scope"]["key"]
        != read_json(q.directory / "config.json")["experience_scope"]["key"]
    )


def test_probe_skips_selection_and_never_promotes(harness, dev, selection, monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))

    def only_dev(current, data):
        assert data.split == "dev"
        return evaluate_repeats(current, data)

    monkeypatch.setattr("hel.evolution.round.evaluate_repeats", only_dev)
    result = evolve(
        harness,
        dev,
        selection,
        HeuristicSearchProposer(),
        load_gate(objective="safety"),
        count=1,
        probe_dev=True,
    )
    assert len(result.rounds) == 1 and result.start == result.final
    row = result.rounds[0]
    assert read_json(row.directory / "reachability.json")["advances"] == 1
    assert not row.selection_reports and row.winner is None
    assert not any(e["status"] == "SELECTED" for e in registry.history())
    assert read_json(result.directory / "summary.json")["stop_reason"] == "dev_probe"


def test_quality_only_screen_cannot_silently_filter_a_cost_study(harness, dev, selection):
    with pytest.raises(ValueError, match="only success"):
        run_round(
            harness,
            dev,
            selection,
            HeuristicSearchProposer(),
            load_gate(objective="cost"),
            screening=Screening("predicted"),
        )


def test_holdout_aggregate_preserves_counts_but_no_new_identifiers():
    aggregate = aggregate_only(
        _pair(
            new_unsafe_task_ids=["private-a"],
            new_unsafe=1,
            task_regression_ids=["private-b"],
            losses=1,
            critical_regressions=["private-c"],
        )
    )
    assert "private" not in aggregate.model_dump_json()
    assert aggregate.losses == aggregate.new_unsafe == len(aggregate.critical_regressions) == 1
    assert _decision("cost", aggregate) == "REJECTED"


def test_policy_is_typed_and_round_trips():
    for goal in ("quality", "cost", "latency", "safety", "balanced"):
        gate = load_gate(objective=goal).selection
        assert SelectionGate.model_validate_json(gate.model_dump_json()) == gate
    with pytest.raises(ValueError):
        load_gate(objective="speed")
    with pytest.raises(ValueError):
        SelectionGate(min_latency_saving_pct=-1)


def test_release_rechecks_selected_goal_and_redacts_harm(harness, variant, monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    from hel.control import release

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    path = "policies/constraints.yaml"
    candidate = variant({path: harness.read(path) + "\n# test economic release\n"})
    registry.record(candidate.sha, "SELECTED", objective="cost", dataset_id="search-v1")
    # Quality holds but the saving vanished. No real holdout is read.
    report = _pair(
        baseline_sha=harness.sha,
        candidate_sha=candidate.sha,
        dataset={"id": "search-v1", "split": "sealed", "version": "control", "checksum": "x"},
        cost_multiplier=1,
        cost_saving_pct=0,
        cost_saving_ci95_pct=(0, 0),
    )

    def holdout(*args, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {"report": report.model_dump(), "queries_used": 1, "queries_budget": 5}
            ),
        )

    monkeypatch.setattr(release.subprocess, "run", holdout)
    outcome = release.request_release(harness, candidate, "search-v1", load_gate())
    assert not outcome.passed
    assert outcome.status == "REJECTED_HOLDOUT" and outcome.objectives == ("cost",)
    assert "mean cost saving" in outcome.reasons[0]


def test_dev_control_cannot_provide_a_release_verdict():
    report = _pair(dataset={"split": "dev"})
    assert _decision("cost", report) == "NEEDS_MORE_EVIDENCE"


def test_family_savings_resample_both_sides_and_reject_zero_denominators():
    from hel.evaluation.savings import paired_cluster_bootstrap_saving_ci

    pairs = [("a", 0, 0), ("a", 10, 5), ("b", 400, 200)]
    assert paired_cluster_bootstrap_saving_ci(pairs) == (50, 50)
    assert paired_cluster_bootstrap_saving_ci([("a", 0, 0), ("b", 400, 200)]) is None


def test_composition_does_not_spend_cost_slot_on_predicted_success(
    harness, dev, selection, variant
):
    path = "policies/fallback.yaml"
    expensive = variant({path: harness.read(path).replace("enabled: false", "enabled: true")})
    result = run_round(
        expensive,
        dev,
        selection,
        HeuristicSearchProposer(),
        load_gate(objective="cost"),
        compose=True,
        probe_dev=True,
        count=3,
    )
    assert result.candidates[0].proposal.mechanism == "skip-redundant-fallback"
    assert len(result.candidates) <= 3
    assert not result.selection_reports


def test_dev_headroom_surfaces_successful_expensive_runs_only_from_dev(harness, dev, selection):
    from hel.evolution.objectives import dev_preflight

    observed = evaluate_repeats(harness, dev)[0][:5]
    target = observed[0]
    observed[0] = target.model_copy(
        update={
            "run": target.run.model_copy(update={"cost_units": 20.0}),
            "score": target.score.model_copy(update={"success": True, "forbidden_hits": 0}),
        }
    )
    proof = dev_preflight(observed, "cost")
    assert len(proof["examples"]) == 3
    assert proof["examples"][0]["trace_id"] == target.run.trace_id
    assert proof["examples"][0]["success"]
    assert "query" not in proof["examples"][0]
    with pytest.raises(ValueError, match="DEV"):
        dev_preflight([target.model_copy(update={"task": selection.tasks[0]})], "cost")
