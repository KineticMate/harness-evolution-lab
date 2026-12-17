"""Contract checks with stub rankings. Neither HEL nor GEAR search is invoked."""

from pathlib import Path

import pytest

from hel.studies.gear_evaluator import DevEvaluator, Ranking

REPO = Path(__file__).resolve().parents[1]
SHA = "a" * 64


def test_common_interface_redacts_and_rejects_missing_or_malformed_rankings():
    evaluator = DevEvaluator(REPO)
    inputs = evaluator.inputs()
    assert len(inputs) == 117
    assert all(set(task.model_dump()) == {"task_id", "query"} for task in inputs)
    rows = tuple(
        Ranking(task_id=t.task_id, harness_sha256=SHA, status="failed", results=()) for t in inputs
    )
    outcomes = evaluator.evaluate_block(SHA, rows)
    assert len(outcomes) == len(inputs)
    assert all(not outcome.success and outcome.status == "failed" for outcome in outcomes)
    with pytest.raises(ValueError, match="exposure"):
        evaluator.evaluate_block(SHA, rows[1:])
    with pytest.raises(ValueError, match="exposure"):
        evaluator.evaluate_block(SHA, (rows[-1], *rows[1:]))
    for changes in [
        {"harness_sha256": "b" * 64},
        {"success": True, "status": "ok", "results": ("unknown",)},
        {"status": "ok", "results": ("p001", "p001")},
        {"results": ("p001",)},
    ]:
        with pytest.raises(ValueError):
            evaluator.evaluate_block(SHA, (rows[0].model_copy(update=changes), *rows[1:]))
    with pytest.raises(ValueError):
        Ranking.model_validate({**rows[0].model_dump(), "success": True})


def test_rejects_drifted_public_fixture_before_loading(tmp_path):
    target = tmp_path / "datasets" / "search-v1"
    target.mkdir(parents=True)
    (target / "dev.jsonl").write_text("[]")
    with pytest.raises(ValueError, match="drift"):
        DevEvaluator(tmp_path)
