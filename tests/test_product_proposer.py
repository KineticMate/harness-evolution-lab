"""Unit tests for DEV-only Product Search proposal ranking."""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

import pytest

from hel.core.harness import load_harness
from hel.core.types import EvidencePack, FailureCluster, PredictedEffect, Proposal
from hel.evolution.proposer import ProposerContext
from hel.evolution.search_proposer import rank_product_search_actions
from scripts.product_proposer import choose


def _cluster(category: str, count: int = 3) -> FailureCluster:
    return FailureCluster(
        cluster_id=f"cluster-{category}",
        category=category,
        count=count,
        sample_size=10,
        severity="high",
        trace_ids=["trace-1"],
        observed_pattern=category,
        linked_artifacts=[],
        examples=[],
    )


def _proposal(action: str) -> Proposal:
    return Proposal(
        proposal_id=f"proposal-{action}",
        base_harness_sha="base",
        mechanism=action,
        hypothesis=action,
        predicted_effect=PredictedEffect(expected_delta_pp=0, target_failure="test"),
        evidence_trace_ids=[],
        edits={"policies/retrieval.yaml": "field_weights: {}\n"},
    )


def _context(*categories: str) -> ProposerContext:
    harness = load_harness(Path("tests/fixtures/search-agent-v0.1.0"))
    evidence = EvidencePack(
        harness_sha=harness.sha,
        dataset={"split": "dev", "n_tasks": 10},
        baseline_metrics={},
        clusters=[_cluster(category) for category in categories],
        constraints={},
    )
    return ProposerContext(evidence, harness.manifest, harness.sha, harness.files)


def test_ranking_follows_current_failure_evidence_not_action_name():
    options = {action: _proposal(action) for action in ("description-weight", "constraint-filter")}
    ranked = rank_product_search_actions(_context("constraint_lost"), options)
    assert [(item.action, item.score) for item in ranked] == [
        ("constraint-filter", 4.5),
        ("description-weight", 0.0),
    ]


@dataclass
class _Lab:
    options_value: dict[str, Proposal]
    evidence_value: EvidencePack

    def __post_init__(self):
        self._harness = load_harness(Path("tests/fixtures/search-agent-v0.1.0"))

    def options(self, parent_id: str):
        assert parent_id == "parent"
        return self.options_value

    def harness(self, parent_id: str):
        assert parent_id == "parent"
        return self._harness

    def evidence(self, parent_id: str):
        assert parent_id == "parent"
        return self.evidence_value


def test_choose_uses_seed_only_to_resolve_equal_evidence():
    actions = ("constraint-filter", "description-weight", "weight-title-1", "weight-title-3")
    context = _context("constraint_lost")
    lab = _Lab({action: _proposal(action) for action in actions}, context.evidence)
    first = choose(1, "parent", lab, random.Random(4))
    second = choose(1, "parent", lab, random.Random(4))
    assert first == second
    assert first["actions"][0] == "constraint-filter"
    assert len(first["actions"]) == 3
    assert first["selected_evidence"]["constraint-filter"] == ["constraint_lost"]


def test_choose_rejects_too_small_legal_menu():
    context = _context("constraint_lost")
    lab = _Lab({"constraint-filter": _proposal("constraint-filter")}, context.evidence)
    with pytest.raises(ValueError, match="at least three"):
        choose(1, "parent", lab, random.Random(0))
