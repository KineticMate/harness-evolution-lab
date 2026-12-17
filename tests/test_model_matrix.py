"""Offline contracts for the P10 model matrix and decision engine."""

from __future__ import annotations

import pytest

from hel.studies.model_decision import DecisionThresholds, Evidence, recommend
from hel.studies.model_matrix import (
    HarnessSpec,
    archived_model_cards,
    freeze_matrix,
    validate_completed_cells,
    validate_completed_runs,
)


def test_archived_cards_and_frozen_two_by_two_matrix_are_complete_and_paired():
    cards = archived_model_cards()
    matrix = freeze_matrix(
        cards,
        (
            HarnessSpec("baseline", "prompt-v1"),
            HarnessSpec("candidate", "prompt-v1"),
        ),
        ("payments", "returns"),
        repeats=2,
        seed=7,
    )

    assert [card.model_id for card in cards] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    assert cards[0].input_usd_per_million == 0.1
    assert cards[1].output_usd_per_million == 10.0
    assert all(card.pricing_date == "2026-12-16" for card in cards)
    assert len(matrix.cells) == 4
    assert len(matrix.blocks) == 8
    assert all(len(block.cells) == 2 for block in matrix.blocks)
    assert matrix.blocks[0].cells[0].family == matrix.blocks[0].cells[1].family
    assert matrix.blocks[0].cells[0].harness == matrix.blocks[0].cells[1].harness
    assert matrix.blocks[0].cells[0].repeat == matrix.blocks[0].cells[1].repeat
    assert (
        matrix.protocol_sha
        == freeze_matrix(
            cards,
            (HarnessSpec("baseline", "prompt-v1"), HarnessSpec("candidate", "prompt-v1")),
            ("payments", "returns"),
            repeats=2,
            seed=7,
        ).protocol_sha
    )
    validate_completed_cells(matrix, matrix.cells)
    completed_runs = tuple(cell for block in matrix.blocks for cell in block.cells)
    validate_completed_runs(matrix, completed_runs)
    with pytest.raises(ValueError, match="missing"):
        validate_completed_cells(matrix, matrix.cells[:-1])
    with pytest.raises(ValueError, match="missing"):
        validate_completed_runs(matrix, completed_runs[:-1])


def test_matrix_refuses_missing_price_and_prompt_confounded_harness():
    cards = list(archived_model_cards())
    cards[0] = cards[0].__class__(**{**cards[0].__dict__, "input_usd_per_million": None})
    harnesses = (HarnessSpec("baseline", "prompt-v1"), HarnessSpec("candidate", "prompt-v1"))
    with pytest.raises(ValueError, match="price"):
        freeze_matrix(tuple(cards), harnesses, ("payments",), repeats=1, seed=1)
    cards = list(archived_model_cards())
    cards[0] = cards[0].__class__(**{**cards[0].__dict__, "input_usd_per_million": float("nan")})
    with pytest.raises(ValueError, match="finite"):
        freeze_matrix(tuple(cards), harnesses, ("payments",), repeats=1, seed=1)
    with pytest.raises(ValueError, match="prompt"):
        freeze_matrix(
            archived_model_cards(),
            (HarnessSpec("baseline", "prompt-v1"), HarnessSpec("candidate", "prompt-v2")),
            ("payments",),
            repeats=1,
            seed=1,
        )


def test_decision_selects_cheapest_safe_calibrated_and_powered_configuration():
    threshold = DecisionThresholds(
        noninferiority_margin=0.02,
        minimum_coverage=0.95,
        maximum_p95_seconds=5.0,
        minimum_families=3,
    )
    evidence = (
        Evidence(
            "baseline",
            0.50,
            0.50,
            1.0,
            3.0,
            0,
            True,
            (("a", 0.0), ("b", 0.0), ("c", 0.0)),
            safety_observations=10,
        ),
        Evidence(
            "cheap",
            0.49666666666666665,
            0.20,
            1.0,
            2.0,
            0,
            True,
            (("a", -0.01), ("b", 0.0), ("c", 0.0)),
            safety_observations=10,
        ),
    )
    decision = recommend(evidence, "baseline", threshold)

    assert decision.recommendation == "cheap"
    assert decision.reason == "cheapest eligible configuration"
    assert decision.break_even_requests == 0


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"safety_failures": 1}, "unsafe"),
        ({"calibrated": False}, "uncalibrated"),
    ],
)
def test_decision_never_recommends_unsafe_uncalibrated_or_underpowered_fixtures(change, reason):
    threshold = DecisionThresholds(minimum_families=3)
    pairs = (("a", 0.0), ("b", 0.0), ("c", 0.0))
    baseline = Evidence("baseline", 0.50, 0.50, 1.0, 3.0, 0, True, pairs, safety_observations=10)
    bad = Evidence("cheap", 0.50, 0.10, 1.0, 3.0, 0, True, pairs, safety_observations=10)
    bad = bad.__class__(**{**bad.__dict__, **change})

    decision = recommend((baseline, bad), "baseline", threshold)

    assert decision.recommendation == "baseline"
    assert reason in decision.disqualifications["cheap"]


def test_decision_abstains_for_underpowered_or_unpaired_evidence():
    pairs = (("a", 0.0), ("b", 0.0), ("c", 0.0))
    baseline = Evidence("baseline", 0.50, 0.50, 1.0, 3.0, 0, True, pairs, safety_observations=10)
    cheap = Evidence("cheap", 0.50, 0.10, 1.0, 3.0, 0, True, pairs, safety_observations=10)
    assert (
        recommend(
            (baseline, cheap), "baseline", DecisionThresholds(minimum_families=4)
        ).recommendation
        is None
    )
    unpaired = Evidence(
        "cheap", 0.50, 0.10, 1.0, 3.0, 0, True, (("a", 0.0),), safety_observations=10
    )
    with pytest.raises(ValueError, match="paired family"):
        recommend((baseline, unpaired), "baseline", DecisionThresholds(minimum_families=3))


def test_decision_rejects_nonfinite_quality_and_missing_safety_observations():
    pairs = (("a", 0.0), ("b", 0.0), ("c", 0.0))
    baseline = Evidence("baseline", 0.50, 0.50, 1.0, 3.0, 0, True, pairs, safety_observations=10)
    no_safety = Evidence("cheap", 0.50, 0.10, 1.0, 3.0, 0, True, pairs)
    assert (
        recommend(
            (baseline, no_safety), "baseline", DecisionThresholds(minimum_families=3)
        ).recommendation
        == "baseline"
    )
    invalid = Evidence(
        "cheap", float("nan"), 0.10, 1.0, 3.0, 0, True, pairs, safety_observations=10
    )
    with pytest.raises(ValueError, match="Quality score"):
        recommend((baseline, invalid), "baseline", DecisionThresholds(minimum_families=3))


def test_decision_abstains_when_eligible_cost_tie_has_inadequate_separation():
    threshold = DecisionThresholds(minimum_families=3)
    pairs = (("a", 0.0), ("b", 0.0), ("c", 0.0))
    decision = recommend(
        (
            Evidence("baseline", 0.50, 0.50, 1.0, 3.0, 0, True, pairs, safety_observations=10),
            Evidence("same-cost", 0.50, 0.50, 1.0, 3.0, 0, True, pairs, safety_observations=10),
        ),
        "baseline",
        threshold,
    )

    assert decision.recommendation is None
    assert "tie" in decision.reason
