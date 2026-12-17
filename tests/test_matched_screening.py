"""The matched-screening report is logical work, never an API-cost estimate."""

import importlib.util
from pathlib import Path


def _module():
    path = Path(__file__).parents[1] / "scripts" / "matched_screening.py"
    spec = importlib.util.spec_from_file_location("matched_screening", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_study_summary_reports_recall_losses_and_total_logical_pairs():
    summary = _module().study_summary(
        [
            {
                "policy": "staged",
                "reference": "winner",
                "winner": "winner",
                "eligible_lost": [],
                "decision": "WINNER",
                "dev_pairs": 30,
                "selection_pairs": 10,
                "selection_task_losses": 0,
                "critical_regressions": 0,
            },
            {
                "policy": "staged",
                "reference": "other",
                "winner": None,
                "eligible_lost": ["eligible"],
                "decision": "NO_CHANGE",
                "dev_pairs": 30,
                "selection_pairs": 0,
                "selection_task_losses": 0,
                "critical_regressions": 0,
            },
        ]
    )["staged"]
    assert summary == {
        "rows": 2,
        "reference_winners": 2,
        "reference_winners_retained": 1,
        "winner_recall": 0.5,
        "eligible_proposals_lost": 1,
        "extra_no_change": 1,
        "selection_pairs": 10,
        "dev_pairs": 60,
        "total_logical_evaluation_pairs": 70,
        "selection_task_losses": 0,
        "critical_regressions": 0,
        "decisions": {"NO_CHANGE": 1, "WINNER": 1},
    }


def test_zero_rows_are_explicit_for_unrun_policy():
    empty = _module().study_summary([])["random"]
    assert empty["rows"] == 0
    assert empty["winner_recall"] == 0.0
    assert empty["total_logical_evaluation_pairs"] == 0


def test_reference_recipe_pins_source_order_independent_of_global_defaults():
    recipe = _module().reference_recipe("orders", "heuristic")

    assert recipe.recipe.identifier == "matched-reference-v1"
    assert recipe.recipe.screening.strategy == "full"
    assert recipe.recipe.operators.rank == "source"


def test_frozen_orders_pool_checks_proposal_ids_shas_and_order():
    module = _module()
    expected = module.FROZEN_POOLS["orders"][0]
    candidates = [
        type(
            "Candidate",
            (),
            {
                "proposal": type("Proposal", (), {"proposal_id": proposal_id})(),
                "harness": type("Harness", (), {"sha": sha})(),
            },
        )()
        for proposal_id, sha in expected
    ]

    module.assert_frozen_pool("orders", 1, candidates)
    candidates[0], candidates[1] = candidates[1], candidates[0]
    try:
        module.assert_frozen_pool("orders", 1, candidates)
    except ValueError as exc:
        assert "pool drifted" in str(exc)
    else:
        raise AssertionError("proposal order drift must fail")


def test_frozen_rows_rejects_any_historical_cell_change():
    module = _module()
    rows = [{"domain": "search", "result": "WINNER"}]
    digest = module.sha256_text(module.canonical_json(rows))
    module.FROZEN_ROWS_SHA["search"] = digest

    assert module.assert_frozen_rows("search", rows) == digest
    rows[0]["result"] = "NO_CHANGE"
    try:
        module.assert_frozen_rows("search", rows)
    except ValueError as exc:
        assert "replay rows drifted" in str(exc)
    else:
        raise AssertionError("historical cell drift must fail")
