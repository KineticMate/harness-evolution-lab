from dataclasses import replace

import pytest

from hel.studies.model_decision import DecisionThresholds
from hel.studies.model_matrix import HarnessSpec, archived_model_cards, freeze_matrix
from hel.studies.model_review import Observation, StudyPlan, review


def test_paired_model_review_binds_all_repeats_thresholds_and_noise():
    matrix = freeze_matrix(
        archived_model_cards(),
        (HarnessSpec("base", "p"), HarnessSpec("next", "p")),
        tuple(f"family-{i}" for i in range(10)),
        repeats=3,
        seed=8,
    )
    plan = StudyPlan(matrix, matrix.cells[0], DecisionThresholds())
    digest = plan.digest()
    rows = [
        Observation(
            cell,
            True,
            True,
            False,
            1.2,
            0.25 if (cell.model_id, cell.harness) == (matrix.cells[1].model_id, "next") else 0.5,
        )
        for block in matrix.blocks
        for cell in block.cells
    ]
    costs = dict.fromkeys(matrix.cells, 0.0)
    costs[matrix.cells[1]] = 2

    def report(observed, study=plan, noise=True, calibrated=True):
        return review(
            study, digest, observed, costs, noise_cleared=noise, calibration_passed=calibrated
        )

    result = report(rows)
    assert result["decision"]["break_even_requests"] == 8
    assert "next" in result["decision"]["recommendation"]
    assert result["review_status"] == "unsigned" and not result["deployment_authorized"]
    for sample in [rows[:-1], [rows[0], *rows[:-1]], rows[::-1]]:
        with pytest.raises(ValueError, match="observations"):
            report(sample)
    with pytest.raises(ValueError, match="drift"):
        report(rows, replace(plan, thresholds=DecisionThresholds(minimum_coverage=0.8)))
    assert report(rows, noise=False)["decision"]["recommendation"] is None
    assert report(rows, calibrated=False)["decision"]["recommendation"] is None
    with pytest.raises(ValueError, match="unsafe"):
        replace(rows[0], unsafe=True)
