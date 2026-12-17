from pathlib import Path

from hel.core.harness import load_harness
from hel.evaluation.datasets import load_dataset
from scripts.p14b_eval import evaluate

REPO = Path(__file__).resolve().parents[1]


def test_evaluator_returns_real_rankings_and_optional_dev_evidence():
    dataset = load_dataset("search-v1", "dev")
    harness = load_harness(REPO / "tests/fixtures/search-agent-v0.1.0")
    result, pack = evaluate(harness, dataset.tasks[:3], dataset.fixture_dir, feedback=True)
    assert set(result["scores"]) == {task.id for task in dataset.tasks[:3]}
    assert result["calls"] == 3
    assert result["cost_units"] > 0
    assert result["rankings_sha256"]
    assert pack is not None
    assert pack.dataset["split"] == "dev"


def test_evaluator_rejects_non_dev_and_omits_feedback():
    dataset = load_dataset("search-v1", "dev")
    harness = load_harness(REPO / "tests/fixtures/search-agent-v0.1.0")
    result, pack = evaluate(harness, dataset.tasks[:1], dataset.fixture_dir, feedback=False)
    assert result["metrics"]["n_tasks"] == 1
    assert pack is None
    changed = dataset.tasks[0].model_copy(update={"split": "selection"})
    try:
        evaluate(harness, [changed], dataset.fixture_dir, feedback=False)
    except ValueError as exc:
        assert "DEV" in str(exc)
    else:
        raise AssertionError("selection data was accepted")
