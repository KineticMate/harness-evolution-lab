from __future__ import annotations

import pytest

from hel.adapters.search.intent_segments import segment


@pytest.mark.parametrize(
    ("query", "calls", "expected"),
    [
        ("I need a yoga mat and a water bottle", 2, ["a yoga mat", "a water bottle"]),
        ("Find notebooks, pens, and desk lamps", 3, ["notebooks", "pens", "desk lamps"]),
        ("Please show me hiking boots — a rain jacket", 2, ["hiking boots", "a rain jacket"]),
        (
            "I need a backpack. I also need a lunch box.",
            2,
            ["a backpack", "a lunch box"],
        ),
        ("both tea and coffee", 2, ["tea", "coffee"]),
        ("find a mug plus a coaster", 2, ["a mug", "a coaster"]),
    ],
)
def test_segments_clear_independent_shopping_requests(
    query: str, calls: int, expected: list[str]
) -> None:
    assert segment(query, calls) == expected


def test_respects_a_smaller_call_budget_without_dropping_an_intent() -> None:
    assert segment("notebooks and pens and desk lamps", 2) == [
        "notebooks",
        "pens and desk lamps",
    ]


@pytest.mark.parametrize(
    "query",
    [
        "red and blue pens",
        "small and large storage boxes",
        "10 x 20 cm and 20 x 30 cm frames",
        "two or three packs of batteries",
        "gloves without latex and powder",
        "a waterproof and windproof jacket",
        "black-and-white print",
        "apples and apples",
    ],
)
def test_keeps_ambiguous_compounds_attributes_dimensions_and_negation_together(query: str) -> None:
    assert segment(query, 3) == [query]


@pytest.mark.parametrize(
    ("query", "calls"),
    [
        ("wireless headphones", 3),
        ("red and blue pens", 1),
        ("", 5),
        ("   ", 2),
    ],
)
def test_returns_the_original_single_query_when_it_is_not_safe_to_split(
    query: str, calls: int
) -> None:
    assert segment(query, calls) == [query]


def test_negated_second_intent_is_not_lost_to_a_split() -> None:
    query = "a black backpack and a white shirt without a logo"
    assert segment(query, 2) == [query]
