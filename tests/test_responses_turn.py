import pytest

from hel.adapters.responses import responses_turn
from hel.control.openai_budget import OpenAIPrice, PricedRequest
from hel.control.spend import SpendLimitReached, ledger_scope

MODEL = "gpt-6.2-sol"
PRICE = OpenAIPrice(MODEL, "2026-12-17", 2.0, 10.0, 0.1)
REQUEST = PricedRequest("evaluate", "trial-1", MODEL, "2026-12-17", 6000, 1000)
CALL = {"type": "function_call", "name": "inspect", "call_id": "c", "arguments": "{}"}
TEXT = {"type": "message", "content": [{"type": "output_text", "text": "done"}]}
REFUSAL = {"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}


def turn(send):
    return responses_turn(
        REQUEST,
        PRICE,
        "inspect",
        {"inspect": {"type": "object", "properties": {}, "additionalProperties": False}},
        send_once=send,
    )


@pytest.mark.parametrize(
    ("output", "status"),
    [
        ([CALL], "completed"),
        ([TEXT], "completed"),
        ([CALL, REFUSAL], "refused"),
        ([CALL, CALL], "incomplete"),
        ([dict(CALL, name="delete")], "incomplete"),
        ([dict(CALL, arguments="{")], "incomplete"),
        ([], "incomplete"),
    ],
)
def test_turn(output, status):
    sent = []

    def send(payload):
        sent.append(payload)
        return {
            "id": "resp_1",
            "model": MODEL,
            "status": "completed",
            "output": output,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 5},
            },
        }

    with ledger_scope(1) as ledger:
        result = turn(send)
        assert ledger.spent_usd == pytest.approx(0.0004)
    assert len(sent) == 1 and sent[0]["store"] is False
    assert result.status == status
    assert bool(result.calls) == (output == [CALL])
    assert result.text == ("done" if output == [TEXT] else "")


def test_no_uncapped_or_unfunded_call():
    with pytest.raises(ValueError):
        turn(lambda _: pytest.fail())
    with ledger_scope(0.0001), pytest.raises(SpendLimitReached):
        turn(lambda _: pytest.fail())


def test_timeout_never_retries_or_reuses_unreconciled_budget():
    calls = []

    def timeout(payload):
        calls.append(payload)
        raise TimeoutError

    with ledger_scope(1) as ledger:
        with pytest.raises(TimeoutError):
            turn(timeout)
        assert ledger.report()["unknown_bound_usd"] == pytest.approx(0.022)
        with pytest.raises(SpendLimitReached):
            turn(timeout)
    assert len(calls) == 1
