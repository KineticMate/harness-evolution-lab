from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts.p14b_gepa import run

pytestmark = pytest.mark.skipif(
    not os.environ.get("P14_GEAR_ROOT"),
    reason="set P14_GEAR_ROOT to run pinned-upstream adapter tests",
)


class SyntheticLab:
    base = "base"
    base_sha = "sha-base"
    families = {f"task-{index}": f"family-{index // 2}" for index in range(20)}
    categories = {
        task: (
            "negative_constraint"
            if index % 5 == 0
            else "vocabulary"
            if index % 5 == 1
            else "broad_intent"
            if index % 5 == 2
            else "multi_variant"
            if index % 5 == 3
            else "exact_product"
        )
        for index, task in enumerate(families)
    }

    def __init__(self) -> None:
        self.created: list[tuple[int, str, str, str]] = []
        self.finished: list[tuple[int, str]] = []
        self.score_requests: list[tuple[str, tuple[str, ...]]] = []

    def options(self, _: str) -> dict[str, object]:
        used = {action for _, _, _, action in self.created}
        actions = (
            "constraint-filter",
            "mined-expansions",
            "broad-default-routing",
            "generic-cue-routing",
            "description-weight",
            "weight-title-1",
            "weight-description-2",
            "weight-attributes-2",
            "weight-category-2",
            "expansion-weight-0.8",
            "diversify-precise-1",
            "bm25-b-0.25",
            "bm25-k1-2",
            "fallback-enable",
            "fallback-min-results-3",
            "routing-attribute-material",
            "retrieval-pool-30",
            "retrieval-k1-1.6",
        )
        return {action: object() for action in actions if action not in used}

    def create(self, generation: int, parent_id: str, candidate_id: str, action: str) -> str:
        self.created.append((generation, parent_id, candidate_id, action))
        return "sha-" + candidate_id

    def scores(self, candidate_id: str, task_ids: tuple[str, ...]) -> dict[str, int]:
        self.score_requests.append((candidate_id, task_ids))
        if candidate_id == self.base:
            return {task_id: int(index % 5 not in (0, 1)) for index, task_id in enumerate(task_ids)}
        generation = int(candidate_id.split("-", 1)[0][1:])
        variant = int(candidate_id.rsplit("-", 1)[1])
        return {
            task_id: int((index + generation + variant) % 7 != 0)
            for index, task_id in enumerate(task_ids)
        }

    def finish(self, generation: int, incumbent_id: str) -> None:
        self.finished.append((generation, incumbent_id))


def test_runs_real_gepa_with_five_independent_generations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(Path(os.environ["P14_GEAR_ROOT"]) / "python"))
    lab = SyntheticLab()
    result = run(17, lab)

    assert result["engine"] == "gear-gepa"
    expected_generations = [generation for generation in range(1, 6) for _ in range(3)]
    assert [row[0] for row in lab.created] == expected_generations
    assert len({row[2] for row in lab.created}) == 15
    assert len({row[3] for row in lab.created}) == 15
    assert [generation for generation, _ in lab.finished] == [1, 2, 3, 4, 5]
    assert [row["generation"] for row in result["generations"]] == [1, 2, 3, 4, 5]
    assert all(len(row["created"]) == 3 for row in result["generations"])
    assert any(operation["kind"] == "diagnose_seed" for operation in result["operations"])
    assert any(operation["scope"] == "global" for operation in result["operations"])
    assert all(set(task_ids) <= set(lab.families) for _, task_ids in lab.score_requests)
    assert result["evaluations_used"] <= 16 * len(lab.families)


def test_rejects_nonbinary_or_incomplete_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(os.environ["P14_GEAR_ROOT"]) / "python"))

    class Broken(SyntheticLab):
        def scores(self, candidate_id: str, task_ids: tuple[str, ...]) -> dict[str, int]:
            return {task_ids[0]: 2}

    with pytest.raises(ValueError, match="invalid binary"):
        run(17, Broken())
