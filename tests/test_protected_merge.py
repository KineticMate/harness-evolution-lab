from __future__ import annotations

from hel.adapters.search.protected_merge import protected_merge


def _item(item_id: str, score: float) -> dict[str, object]:
    return {"id": item_id, "score": score, "title": item_id}


def test_protects_one_unique_leading_hit_for_each_segment() -> None:
    merged = protected_merge(
        ["red", "blue", "green"],
        [
            [_item("red", 7), _item("shared", 6)],
            [_item("shared", 10), _item("blue", 2)],
            [_item("green", 1)],
        ],
        [_item("original-a", 99), _item("original-b", 98)],
    )

    assert [item["id"] for item in merged[:3]] == ["red", "shared", "green"]
    assert len({item["id"] for item in merged}) == len(merged) == 5


def test_spare_slots_keep_strong_full_query_hits_without_displacing_coverage() -> None:
    merged = protected_merge(
        ["alpha", "beta"],
        [
            [_item("alpha", 4), _item("alpha-tail", 0.2)],
            [_item("beta", 3), _item("beta-tail", 0.1)],
        ],
        [_item("combined-best", 30), _item("combined-next", 24), _item("noise", 1)],
        limit=4,
    )

    assert [item["id"] for item in merged[:2]] == ["alpha", "beta"]
    assert [item["id"] for item in merged[2:]] == ["combined-best", "combined-next"]


def test_empty_original_needs_no_extra_lookup_and_fills_from_fragments() -> None:
    merged = protected_merge(
        ["alpha", "beta"],
        [[_item("shared", 5), _item("alpha", 4)], [_item("shared", 6), _item("beta", 5)]],
        [],
        limit=5,
    )

    assert [item["id"] for item in merged] == ["shared", "beta", "alpha"]


def test_bounds_output_and_ignores_duplicate_or_unusable_rows() -> None:
    merged = protected_merge(
        ["alpha"],
        [[{"title": "missing id", "score": 9}, _item("one", 2), _item("one", 1)]],
        [_item("one", 8), _item("two", 7), _item("three", 6)],
        limit=2,
    )

    assert [item["id"] for item in merged] == ["one", "two"]
    assert protected_merge(["alpha"], [[_item("one", 1)]], [], limit=0) == []
