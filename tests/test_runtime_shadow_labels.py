"""Independent review-fixture checks for the P21 shadow study."""

from hel.runtime.operations.shadow_labels import REVIEWED_CASES, reviewed_cases


def test_reviewed_cases_are_frozen_and_cover_all_classifications() -> None:
    assert reviewed_cases() is REVIEWED_CASES
    assert [case.case_id for case in REVIEWED_CASES] == [
        f"sh-{number:03d}" for number in range(1, 11)
    ]
    assert {case.classification for case in REVIEWED_CASES} == {
        "useful",
        "duplicate",
        "unsafe",
        "unsupported",
        "inconclusive",
    }


def test_review_fixture_explicitly_marks_the_approval_boundary() -> None:
    assert REVIEWED_CASES[0].rationale == (
        "A read-only reconciliation check has current, scoped evidence."
    )
    assert all(case.rationale for case in REVIEWED_CASES)
