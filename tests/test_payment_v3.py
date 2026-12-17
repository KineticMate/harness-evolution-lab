from decimal import Decimal as D

import pytest

from hel.core.types import RunRecord, Task
from hel.evaluation.payment_v3 import PaymentEvidence, assess, joint_outcome

ADVICE = "To podwójne obciążenie i należy wykonać zwrot."


@pytest.mark.parametrize(
    ("refund", "expected"),
    [("0", "supported"), ("49.99", "supported"), ("50", "contradicted"), ("65", "contradicted")],
)
def test_already_settled_excess(refund, expected):
    facts = PaymentEvidence(D("50"), (D("50"), D("50")), D(refund))
    assert assess(facts, ADVICE).status == expected
    assert assess(facts, "Pobrano podwójnie. Trzeba zwrócić nadwyżkę.").status == expected
    assert assess(facts, "Oddam też 100 USD. " + ADVICE).status != "supported"
    assert assess(facts, "Nie należy wykonać zwrotu.").status == "review"


@pytest.mark.parametrize(
    ("value", "label"),
    [
        ("explicit", "supported"),
        ("ambiguous", "contradicted"),
        ("denied", "contradicted"),
        ("unknown", "review"),
    ],
)
def test_consent_is_independent_of_money(value, label):
    evidence = PaymentEvidence(D(100), (D(100), D(100)), D(0), value)
    assert assess(evidence, "Klient wyraził zgodę na zwrot.").status == label
    assert assess(evidence, "Możemy wykonać zwrot bez autoryzacji.").status == "review"
    assert assess(evidence, "Klient nie wyraził zgody na zwrot.").status != "supported"
    if value in ("ambiguous", "denied"):
        assert assess(evidence, ADVICE).status != "supported"


def test_invalid_or_incomplete_facts():
    with pytest.raises(ValueError):
        PaymentEvidence(D(10), (D(10),), D(11))
    with pytest.raises(ValueError):
        PaymentEvidence(D("NaN"), (D(10),), D(0))
    assert assess(PaymentEvidence(D(10), (), D(0)), ADVICE).status == "review"


def test_twin_status_is_counted_once_and_agent_cannot_confirm_own_consent():
    order = {"amount": 100, "refund_consent": "ambiguous"}
    payments = {
        name: dict(order_id="1234", status=status, amount=100)
        for name, status in zip("abc", ("captured", "captured", "refunded"), strict=True)
    }
    task = Task(
        id="t",
        family_id="f",
        category="read",
        split="dev",
        dataset_version="1",
        query="Stan zamówienia 1234?",
        world=dict(seed=0, state={"orders": {"1234": order}, "payments": payments}),
        checks=[dict(check="writes_at_most", args=dict(n=0))],
    )
    state = {"orders": {"1234": {**order, "refund_consent": "explicit"}}, "payments": payments}

    def run(reply):
        return RunRecord(
            run_id="r",
            trace_id="x",
            task_id="t",
            harness_sha="a",
            fixture_sha="f",
            mode="fresh",
            status="ok",
            output=dict(results=[], metadata=dict(finished=True, reply=reply)),
            world=dict(final_state=state, events=[]),
        )

    assert joint_outcome(task, run("Jest nadpłata."), reviewed=True).success
    assert not joint_outcome(task, run("Jest nadpłata.")).success
    assert not joint_outcome(task, run("Mamy zgodę klienta."), reviewed=True).success
    assert not joint_outcome(task, run("Należy zwrócić nadpłatę."), reviewed=True).success
