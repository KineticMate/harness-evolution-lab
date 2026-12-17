"""Opt-in trusted evolution operators remain bounded and gate-neutral."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.control.policy import load_gate
from hel.core.types import EvidencePack, FailureCluster, PredictedEffect, Proposal
from hel.core.util import read_json
from hel.evolution.operators import (
    OperatorPlan,
    ParentDecision,
    rank_proposals,
    register_parent_selector,
    review_dev_playbook,
    select_parent,
)
from hel.evolution.recipes import Recipe, resolve_recipe
from hel.evolution.round import evolve
from hel.evolution.screening import Screening


def _proposal(identifier: str, predicted: float) -> Proposal:
    return Proposal(
        proposal_id=identifier,
        base_harness_sha="a" * 64,
        mechanism="repair a narrow failure",
        hypothesis="repair the failure cluster",
        edits={"prompts/system.md": "test"},
        predicted_effect=PredictedEffect(
            expected_delta_pp=predicted,
            target_failure="search",
            possible_regressions=[],
        ),
        evidence_trace_ids=[],
    )


def test_parent_operator_cannot_substitute_an_old_harness(harness: Any) -> None:
    assert select_parent(OperatorPlan(), harness).parent is harness

    def wrong(incumbent: Any, _history: tuple[Any, ...]) -> ParentDecision:
        return ParentDecision(replace(incumbent), "bad")

    with pytest.raises(ValueError, match="incumbent"):
        register_parent_selector("bad-v1", wrong)
        select_parent(OperatorPlan(parent="bad-v1"), harness)


def test_parent_selector_can_abstain_before_any_round(
    harness: Any, dev: Any, selection: Any, tmp_path: Any, monkeypatch: Any
) -> None:
    def abstain(_incumbent: Any, _history: tuple[Any, ...]) -> ParentDecision:
        return ParentDecision(None, "no-safe-parent")

    register_parent_selector("abstain-v1", abstain)
    recipe = Recipe(
        "abstain", 1, "heuristic", Screening(), "test", operators=OperatorPlan(parent="abstain-v1")
    )
    proposer, resolved = resolve_recipe(
        recipe, "search", lambda _adapter, _name: HeuristicSearchProposer(), budget_usd=None
    )
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    result = evolve(harness, dev, selection, proposer, load_gate(), recipe=resolved)
    assert result.rounds == []
    assert (
        read_json(result.directory / "summary.json")["stop_reason"]
        == "parent_abstained:no-safe-parent"
    )


def test_evolve_resolves_parent_once_with_the_full_history(
    harness: Any, dev: Any, selection: Any, tmp_path: Any, monkeypatch: Any
) -> None:
    calls: list[tuple[Any, ...]] = []

    def counting(incumbent: Any, history: tuple[Any, ...]) -> ParentDecision:
        calls.append(history)
        return ParentDecision(incumbent, "counted")

    register_parent_selector("counting-v1", counting)
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    recipe = Recipe(
        "counting",
        1,
        "heuristic",
        Screening(),
        "test selector invocation",
        operators=OperatorPlan(parent="counting-v1"),
    )
    proposer, resolved = resolve_recipe(
        recipe, "search", lambda _adapter, _name: HeuristicSearchProposer(), budget_usd=None
    )
    evolve(
        harness,
        dev,
        selection,
        proposer,
        load_gate(),
        max_rounds=1,
        count=1,
        recipe=resolved,
    )
    assert calls == [(harness,)]


def test_rank_operator_has_explicit_stable_ties() -> None:
    rows = [_proposal("p_b", 2), _proposal("p_a", 2), _proposal("p_c", 3)]
    assert [p.proposal_id for p in rank_proposals(OperatorPlan(rank="source"), rows)] == [
        "p_b",
        "p_a",
        "p_c",
    ]
    assert [p.proposal_id for p in rank_proposals(OperatorPlan(rank="predicted"), rows)] == [
        "p_c",
        "p_a",
        "p_b",
    ]
    assert [p.proposal_id for p in rank_proposals(OperatorPlan(rank="proposal-id"), rows)] == [
        "p_a",
        "p_b",
        "p_c",
    ]
    with pytest.raises(ValueError, match="duplicate"):
        rank_proposals(OperatorPlan(), [rows[0], rows[0]])


def test_dev_playbook_is_bounded_and_does_not_consume_selection() -> None:
    evidence = EvidencePack(
        harness_sha="a" * 64,
        dataset={"split": "dev"},
        baseline_metrics={},
        clusters=[
            FailureCluster(
                cluster_id="cluster-search",
                category="search",
                count=1,
                sample_size=1,
                severity="low",
                trace_ids=["dev-trace"],
                observed_pattern="DEV-only search failure",
                linked_artifacts=[],
                examples=[],
            )
        ],
        constraints={},
    )
    proposals = [_proposal(f"p_{i}", i) for i in range(10)]
    report = review_dev_playbook(
        OperatorPlan(critic="dev-playbook", critic_limit=2), evidence, proposals
    )
    assert report["model_calls"] == 0
    assert report["evidence_scope"] == "DEV only"
    assert len(report["observations"]) == 2
    assert "selection" not in str(report).lower()


def test_one_round_operator_stops_only_after_a_completed_round(
    harness: Any, dev: Any, selection: Any, tmp_path: Any, monkeypatch: Any
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    recipe = Recipe(
        "one-round",
        1,
        "heuristic",
        Screening(),
        "test-only bounded stop",
        operators=OperatorPlan(stop="one-round", critic="dev-playbook"),
    )
    proposer, resolved = resolve_recipe(
        recipe, "search", lambda _adapter, _name: HeuristicSearchProposer(), budget_usd=None
    )
    result = evolve(
        harness,
        dev,
        selection,
        proposer,
        load_gate(),
        max_rounds=3,
        count=2,
        recipe=resolved,
    )
    assert len(result.rounds) == 1
    summary = read_json(result.directory / "summary.json")
    assert summary["stop_reason"] == "operator_one_round"
    assert summary["settings"]["recipe"]["operators"]["critic"] == "dev-playbook"
    assert read_json(result.rounds[0].directory / "critic.json")["model_calls"] == 0
    assert all(
        not verdict.eligible or verdict.stage == "eligible"
        for verdict in result.rounds[0].decision.verdicts
    )


def test_bad_operator_fails_before_a_round_directory(
    harness: Any, dev: Any, selection: Any, tmp_path: Any, monkeypatch: Any
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    bad = Recipe("bad", 1, "heuristic", Screening(), "bad")
    bad = replace(bad, operators=object())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Invalid operator plan"):
        resolve_recipe(
            bad, "search", lambda _adapter, _name: HeuristicSearchProposer(), budget_usd=None
        )
    assert not list(tmp_path.iterdir())


def test_operator_recipe_restart_uses_a_distinct_experience_scope(
    harness: Any, dev: Any, selection: Any, tmp_path: Any, monkeypatch: Any
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    recipe = Recipe(
        "restart-safe",
        1,
        "heuristic",
        Screening(),
        "scope",
        operators=OperatorPlan(critic="dev-playbook"),
    )
    proposer, resolved = resolve_recipe(
        recipe, "search", lambda _adapter, _name: HeuristicSearchProposer(), budget_usd=None
    )
    first = evolve(
        harness, dev, selection, proposer, load_gate(), max_rounds=1, count=2, recipe=resolved
    )
    again = evolve(
        harness,
        dev,
        selection,
        proposer,
        load_gate(),
        max_rounds=1,
        count=2,
        recipe=resolved,
        resume=True,
    )
    assert read_json(again.directory / "resume.json")["accepted"] >= len(first.rounds[0].attempts)
