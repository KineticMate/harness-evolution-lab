from __future__ import annotations

from pathlib import Path

import pytest

from hel.core.harness import load_harness
from hel.core.types import EvidencePack, FailureCluster, PredictedEffect, Proposal
from scripts.p14b_hel import run

REPO = Path(__file__).resolve().parents[1]
ACTIONS = (
    "constraint-filter",
    "mined-expansions",
    "broad-default-routing",
    "generic-cue-routing",
    "description-weight",
)


class FakeLab:
    base = "base"
    families = {"a": "one", "b": "one", "c": "two", "d": "three"}

    def __init__(self) -> None:
        self.fixture = load_harness(REPO / "tests/fixtures/search-agent-v0.1.0")
        self.created: list[tuple[int, str, str, str]] = []
        self.finished: list[tuple[int, str]] = []
        self.evidence_calls = 0

    def options(self, _: str) -> dict[str, Proposal]:
        return {
            action: Proposal(
                proposal_id=action,
                base_harness_sha=self.fixture.sha,
                mechanism=action,
                hypothesis=action,
                predicted_effect=PredictedEffect(expected_delta_pp=0, target_failure=action),
                evidence_trace_ids=[],
                edits={"policies/constraints.yaml": self.fixture.read("policies/constraints.yaml")},
            )
            for action in ACTIONS
        }

    def harness(self, _: str):
        return self.fixture

    def evidence(self, _: str) -> EvidencePack:
        self.evidence_calls += 1
        cluster = FailureCluster(
            cluster_id="constraint",
            category="constraint_lost",
            count=3,
            sample_size=4,
            severity="high",
            trace_ids=[],
            observed_pattern="constraint",
            linked_artifacts=[],
            examples=[],
        )
        return EvidencePack(
            harness_sha=self.fixture.sha,
            dataset={},
            baseline_metrics={},
            clusters=[cluster],
            constraints={},
        )

    def create(self, generation: int, parent_id: str, candidate_id: str, action: str) -> str:
        self.created.append((generation, parent_id, candidate_id, action))
        return f"sha-{candidate_id}"

    def scores(self, candidate_id: str, task_ids: list[str]) -> dict[str, int]:
        assert task_ids == sorted(self.families)
        if candidate_id.endswith("constraint-filter"):
            return {task_id: 1 for task_id in task_ids}
        if candidate_id == "base":
            return {"a": 0, "b": 0, "c": 1, "d": 1}
        return {"a": 1, "b": 0, "c": 1, "d": 1}

    def finish(self, generation: int, incumbent_id: str) -> None:
        self.finished.append((generation, incumbent_id))


def test_hel_uses_native_priority_and_runs_five_complete_generations():
    lab = FakeLab()
    result = run("hel", 13, lab)

    assert result["evaluations"] == 16
    assert len(result["generations"]) == len(lab.finished) == 5
    assert len(lab.created) == 15
    assert result["generations"][0]["actions"][0] == "constraint-filter"
    assert result["generations"][0]["native_priorities"] == ["constraint-filter"]
    assert result["generations"][0]["winner"] == "hel-g1-constraint-filter"
    assert result["generations"][0]["winner_family_success"] == 1.0
    assert all(
        len(round_["actions"]) == len(set(round_["actions"])) == 3
        for round_ in result["generations"]
    )
    assert lab.evidence_calls == 5


def test_random_uses_seeded_actions_without_evidence_or_quality_feedback():
    first, second = FakeLab(), FakeLab()
    one = run("random", 91, first)
    two = run("random", 91, second)

    assert [row["actions"] for row in one["generations"]] == [
        row["actions"] for row in two["generations"]
    ]
    assert first.evidence_calls == second.evidence_calls == 0
    assert all(len(row["actions"]) == 3 for row in one["generations"])


def test_rejects_bad_strategy_and_incomplete_catalogue():
    lab = FakeLab()
    with pytest.raises(ValueError, match="strategy"):
        run("gear", 1, lab)

    class TooSmall(FakeLab):
        def options(self, parent_id: str) -> dict[str, Proposal]:
            return dict(list(super().options(parent_id).items())[:2])

    with pytest.raises(ValueError, match="three legal"):
        run("random", 1, TooSmall())
