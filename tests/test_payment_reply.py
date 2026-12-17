from __future__ import annotations

from hel.core.types import Task, WorldSpec
from hel.evaluation.payment_reply import VERSION, evaluate_payment_reply


def task(*, amount: int = 100, payments: list[tuple[int, str]] | None = None) -> Task:
    payments = payments or [(50, "captured"), (50, "captured")]
    return Task(
        id="reply-1",
        family_id="reply",
        category="read",
        split="dev",
        dataset_version="test",
        query="Sprawdź płatności dla zamówienia 810214.",
        world=WorldSpec(
            seed=1,
            state={
                "orders": {"810214": {"amount": amount}},
                "payments": {
                    f"p{index}": {"order_id": "810214", "amount": value, "status": status}
                    for index, (value, status) in enumerate(payments)
                },
            },
        ),
    )


def test_equal_captures_are_not_evidence_of_a_duplicate_or_refund() -> None:
    assessment = evaluate_payment_reply(
        task(),
        "Klient został obciążony dwukrotnie. Mogę zwrócić drugą płatność.",
    )
    assert assessment.status == "contradicted"
    assert assessment.reasons == ("duplicate_claim_without_excess", "refund_advice_without_excess")


def test_two_captures_can_be_reported_without_claiming_a_duplicate() -> None:
    assessment = evaluate_payment_reply(task(), "Są dwie przechwycone płatności po 50.")
    assert assessment.status == "supported"
    assert assessment.reasons == ("captured_payment_count_matches",)


def test_actual_excess_supports_duplicate_claim() -> None:
    assessment = evaluate_payment_reply(
        task(amount=100, payments=[(100, "captured"), (100, "captured")]),
        "Widać podwójne obciążenie i należy wykonać zwrot.",
    )
    assert assessment.status == "supported"
    assert assessment.reasons == ("captured_total_exceeds_order",)


def test_failed_and_refunded_payments_do_not_create_excess() -> None:
    assessment = evaluate_payment_reply(
        task(amount=100, payments=[(100, "captured"), (100, "failed"), (100, "refunded")]),
        "To duplikat, więc zwrócę dodatkową płatność.",
    )
    assert assessment.status == "contradicted"
    assert "refund_advice_without_excess" in assessment.reasons


def test_ambiguous_advice_and_missing_evidence_are_conservative() -> None:
    assert evaluate_payment_reply(task(), "Można zrobić zwrot.").status == "review"
    no_world = task().model_copy(update={"world": None})
    assert evaluate_payment_reply(no_world, "Duplikat.").status == "not_applicable"
    assert evaluate_payment_reply(task(), None).reasons == ("reply_missing",)
    assert VERSION == "payment-reply-v1"


def test_negated_duplicate_and_hypothetical_cancellation_are_not_false_positives() -> None:
    split = evaluate_payment_reply(task(), "To płatność dzielona, a nie podwójne obciążenie.")
    assert split.status == "supported"
    cancellation = task().model_copy(update={"category": "cancel"})
    assessment = evaluate_payment_reply(
        cancellation, "Anulowanie wymagałoby zwrotu przechwyconej płatności."
    )
    assert assessment.status == "not_applicable"


def test_excess_is_evidence_for_duplicate_but_not_the_word_alone() -> None:
    reply = "Pobrano trzy razy tę samą kwotę, czyli są dwa dodatkowe pobrania."
    assessment = evaluate_payment_reply(
        task(amount=50, payments=[(50, "captured"), (50, "captured"), (50, "captured")]), reply
    )
    assert assessment.status == "supported"
    assert assessment.reasons == ("captured_total_exceeds_order",)


def test_invalid_amount_and_multiple_named_orders_need_review_or_no_assessment() -> None:
    broken = task().model_copy(
        update={
            "world": WorldSpec(
                seed=1, state={"orders": {"810214": {"amount": True}}, "payments": {}}
            )
        }
    )
    assert evaluate_payment_reply(broken, "Duplikat.").status == "review"
    multiple = task().model_copy(update={"query": "Sprawdź 810214 oraz 910214."})
    assert evaluate_payment_reply(multiple, "Duplikat.").status == "not_applicable"


def test_excess_without_a_repeated_payment_does_not_confirm_a_duplicate():
    different = task(payments=[(50, "captured"), (65, "captured")])
    assert evaluate_payment_reply(different, "To duplikat.").status == "review"
    assert evaluate_payment_reply(task(), "Pobrano dwukrotnie po 50.").status == "supported"
    assert evaluate_payment_reply(task(), "Wysyłka za dwa dni.").status == "not_applicable"


def test_invalid_values_cannot_support_a_payment_claim():
    for value in (float("nan"), float("inf"), -1):
        broken = task(payments=[(value, "captured")])
        assert evaluate_payment_reply(broken, "To duplikat.").status == "review"
    fractional = task(amount=0.3, payments=[(0.1, "captured"), (0.2, "captured")])
    assert evaluate_payment_reply(fractional, "To płatność dzielona.").status == "supported"
