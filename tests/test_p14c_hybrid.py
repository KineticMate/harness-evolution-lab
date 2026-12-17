from __future__ import annotations

from pathlib import Path

from hel.core.harness import load_harness
from hel.core.types import EvidencePack, FailureCluster, PredictedEffect, Proposal
from scripts.p14c_hybrid import run

REPO = Path(__file__).resolve().parents[1]
_ACTIONS = ("constraint-filter", "mined-expansions", "description-weight", "broad-default-routing")


class Lab:
    base = "base"
    families = {f"task-{index}": f"family-{index // 2}" for index in range(30)}
    categories = {
        task: ("negative_constraint" if (index // 2) % 2 else "vocabulary")
        for index, task in enumerate(families)
    }

    def __init__(self) -> None:
        self.fixture = load_harness(REPO / "tests/fixtures/search-agent-v0.1.0")
        self.created: list[tuple[int, str, str, str]] = []
        self.requests: list[tuple[str, tuple[str, ...]]] = []
        self.finished: list[tuple[int, str]] = []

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
            for action in _ACTIONS
        }

    def harness(self, _: str):
        return self.fixture

    def evidence(self, _: str) -> EvidencePack:
        return EvidencePack(
            harness_sha=self.fixture.sha,
            dataset={},
            baseline_metrics={},
            constraints={},
            clusters=[
                FailureCluster(
                    cluster_id="x",
                    category="constraint_lost",
                    count=1,
                    sample_size=1,
                    severity="high",
                    trace_ids=[],
                    observed_pattern="x",
                    linked_artifacts=[],
                    examples=[],
                )
            ],
        )

    def create(self, generation: int, parent: str, candidate: str, action: str) -> str:
        self.created.append((generation, parent, candidate, action))
        return candidate

    def scores(self, candidate: str, ids: list[str]) -> dict[str, int]:
        self.requests.append((candidate, tuple(ids)))
        if candidate == "base":
            return {task: int(task.endswith("0")) for task in ids}
        return {
            task: int(candidate.endswith("constraint-filter") or task.endswith("0")) for task in ids
        }

    def finish(self, generation: int, incumbent: str) -> None:
        self.finished.append((generation, incumbent))


def test_hybrid_runs_3_to_2_to_1_with_full_verification() -> None:
    lab = Lab()
    result = run(19, lab)

    assert len(lab.created) == 15
    assert len(lab.finished) == 5
    assert result["full_evaluations"] == 6
    assert all(len(item["promoted_two"]) == 2 for item in result["generations"])
    assert all(item["promoted_one"] in item["promoted_two"] for item in result["generations"])
    assert all(
        item["candidates"][0]["stages"][0]["families"] == 6 for item in result["generations"]
    )
    full_requests = [ids for _, ids in lab.requests if len(ids) == len(lab.families)]
    assert len(full_requests) == 6


def test_sampling_is_seeded_and_partial_before_full() -> None:
    first, second = Lab(), Lab()
    run(83, first)
    run(83, second)
    assert first.requests == second.requests
    assert all(len(ids) in {12, 22, 30} for candidate, ids in first.requests if candidate != "base")
