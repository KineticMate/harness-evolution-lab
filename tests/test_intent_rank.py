from __future__ import annotations

from hel.adapters.search.intent_rank import rank_intents


def _item(item_id: str, text: str) -> dict[str, object]:
    return {"id": item_id, "title": text, "score": 1.0}


def test_off_is_identity_for_any_query() -> None:
    items = [_item("a", "red widget"), _item("b", "blue gadget")]
    assert rank_intents("red widget and blue gadget", items, "off", 2) is items


def test_non_compound_query_keeps_incoming_order() -> None:
    items = [_item("a", "blue widget"), _item("b", "red widget")]
    ranked = rank_intents("red widget", items, "coverage", 2)
    assert ranked == items


def test_coverage_brings_each_clause_to_the_visible_head() -> None:
    items = [
        _item("a", "alpha cable"),
        _item("b", "alpha adapter"),
        _item("c", "beta case"),
    ]
    ranked = rank_intents("alpha and beta", items, "coverage", 2)
    assert [item["id"] for item in ranked] == ["a", "c", "b"]


def test_coverage_accepts_an_oxford_comma_compound_query() -> None:
    items = [
        _item("a", "alpha cable"),
        _item("b", "alpha adapter"),
        _item("c", "beta case"),
        _item("d", "gamma pouch"),
    ]
    ranked = rank_intents("alpha, beta, and gamma", items, "coverage", 3)
    assert [item["id"] for item in ranked] == ["a", "d", "c", "b"]


def test_item_id_is_not_ranking_evidence() -> None:
    items = [_item("beta", "alpha cable"), _item("a", "alpha adapter")]
    assert rank_intents("alpha and beta", items, "coverage", 2) == items


def test_coverage_preserves_an_already_covered_visible_surface() -> None:
    items = [
        _item("a", "alpha cable"),
        _item("b", "alpha beta"),
        _item("c", "beta adapter"),
    ]
    ranked = rank_intents("alpha cable and beta adapter", items, "coverage", 2)
    assert [item["id"] for item in ranked] == ["a", "b", "c"]


def test_coverage_only_replaces_a_redundant_visible_result() -> None:
    items = [
        _item("a", "alpha cable"),
        _item("b", "beta adapter"),
        _item("c", "gamma pouch"),
    ]
    ranked = rank_intents("alpha and beta and gamma", items, "coverage", 2)
    assert ranked == items


def test_unrepresented_clause_keeps_incoming_order() -> None:
    items = [_item("a", "alpha cable"), _item("b", "alpha adapter")]
    assert rank_intents("alpha and missing", items, "coverage", 2) == items


def test_ranking_is_deterministic_and_preserves_membership() -> None:
    items = [
        _item("a", "alpha cable"),
        _item("b", "alpha beta"),
        _item("c", "beta adapter"),
        _item("d", "unrelated"),
    ]
    first = rank_intents("alpha cable, beta adapter", items, "coverage", 2)
    second = rank_intents("alpha cable, beta adapter", items, "coverage", 2)
    assert first == second
    assert {item["id"] for item in first} == {item["id"] for item in items}


def test_shared_word_does_not_make_an_exact_variant_redundant() -> None:
    items = [_item("a", "board A3"), _item("b", "board A4"), _item("c", "marker")]
    assert rank_intents("board A3 or board A4 and marker", items, "coverage", 2) == items
