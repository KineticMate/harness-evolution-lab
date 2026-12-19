import pytest

from hel.adapters.search.contextual import allow_expansion


def test_always_preserves_unconditional_expansion() -> None:
    assert allow_expansion(
        "one precise request",
        ["one", "precise", "request"],
        "request",
        ["a broad alternative", "another alternative"],
        "always",
    )


def test_focused_admits_the_historical_erasable_writing_case() -> None:
    assert allow_expansion(
        "Find a writing tool for sketching notes that I can erase and revise.",
        ["find", "writ", "tool", "sketch", "note", "erase", "revise"],
        "writ",
        ["pen", "pencil"],
        "focused",
    )


def test_focused_scopes_the_historical_mail_trigger_to_its_own_clause() -> None:
    assert not allow_expansion(
        "For mailing artwork, I need a board-backed A3 envelope, "
        "page-format address stickers, and orientation warnings.",
        [
            "mail",
            "artwork",
            "board",
            "back",
            "a3",
            "envelope",
            "page",
            "format",
            "address",
            "sticker",
            "orientation",
            "warn",
        ],
        "mail",
        ["poly", "mailer", "bag"],
        "focused",
    )


def test_existing_expansion_terms_do_not_make_a_rewrite_broader() -> None:
    assert allow_expansion(
        "erasable pen",
        ["erasable", "pen"],
        "pen",
        ["pen"],
        "sparse",
    )


def test_sparse_allows_only_one_novel_term() -> None:
    assert allow_expansion(
        "fine writing tool",
        ["fine", "writ", "tool"],
        "writ",
        ["pen"],
        "sparse",
    )
    assert not allow_expansion(
        "fine writing tool",
        ["fine", "writ", "tool"],
        "writ",
        ["pen", "pencil"],
        "sparse",
    )


def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown context mode"):
        allow_expansion("query", ["query"], "query", ["other"], "off")  # type: ignore[arg-type]


def test_focused_preserves_short_single_intent_and_bounds_repeated_triggers() -> None:
    assert allow_expansion("nib", ["nib"], "nib", ["desk", "pen"], "focused")
    assert not allow_expansion(
        "nib, nib for my blue fountain pen",
        ["nib", "nib", "blue", "fountain", "pen"],
        "nib",
        ["desk", "pen"],
        "focused",
    )
