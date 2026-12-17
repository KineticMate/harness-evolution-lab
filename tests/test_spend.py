"""Ledger checks use fake models and never contact a provider."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hel.control.spend import (
    SpendLimitReached,
    ledger_scope,
    reserve_model_call,
)
from hel.core.util import read_json, read_jsonl


def request(*, model: str = "priced", max_tokens: int = 5) -> dict[str, object]:
    return {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": "x"}],
    }


def test_ledger_reserves_before_call_and_records_unknown_failure(tmp_path):
    prices = {"priced": (1.0, 2.0)}
    with (
        pytest.raises(RuntimeError, match="provider unavailable"),
        ledger_scope(1.0, tmp_path) as ledger,
        reserve_model_call("proposal", request(), prices),
    ):
        assert ledger.reserved_usd > 0
        raise RuntimeError("provider unavailable")
    report = read_json(tmp_path / "spend.json")
    assert report["outcome"] == "error"
    assert report["reserved_usd"] == 0.0
    assert report["spent_usd"] > 0.0
    assert read_jsonl(tmp_path / "spend.jsonl")[0]["cost_basis"] == "unknown_bound"


def test_ledger_refuses_before_provider_and_accounts_unpriced(tmp_path):
    prices = {"priced": (1.0, 2.0)}
    with ledger_scope(0.000001, tmp_path):
        with pytest.raises(SpendLimitReached), reserve_model_call("proposal", request(), prices):
            pytest.fail("the provider call must not start")
        with (
            pytest.raises(SpendLimitReached, match="no price"),
            reserve_model_call("proposal", request(model="unknown"), prices),
        ):
            pytest.fail("the provider call must not start")
    report = read_json(tmp_path / "spend.json")
    assert report["spent_usd"] == 0.0
    assert report["unpriced_models"] == ["unknown"]
    assert {row["state"] for row in read_jsonl(tmp_path / "spend.jsonl")} >= {"refused", "unpriced"}


def test_actual_usage_is_reconciled_and_uncapped_ledger_tracks_it(tmp_path):
    prices = {"priced": (1.0, 2.0)}
    with ledger_scope(None, tmp_path) as ledger:
        with reserve_model_call("agent.model", request(max_tokens=10), prices) as reservation:
            assert reservation is not None
            reservation.commit(0.000003)
        ledger.event("run:cached", "cache_hit")
    report = read_json(tmp_path / "spend.json")
    assert report["cap_usd"] is None
    assert report["spent_usd"] == pytest.approx(0.000003)
    assert {row["state"] for row in report["entries"]} == {"committed", "cache_hit"}


def test_proposer_is_refused_before_fake_client_is_called(harness, dev, tmp_path):
    from hel.adapters.search.proposer import SURFACE_GUIDE
    from hel.core.adapter import get_adapter
    from hel.evaluation.runner import evaluate
    from hel.evolution.evidence import analyze
    from hel.evolution.llm_proposer import LLMProposer
    from hel.evolution.proposer import ProposerContext

    class Client:
        def __init__(self) -> None:
            self.calls = 0
            self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self.parse))

        def parse(self, **_: object) -> object:
            self.calls += 1
            return SimpleNamespace(stop_reason="end_turn", parsed_output=None)

    scored = evaluate(harness, dev)
    _, evidence = analyze(harness, dev, scored, get_adapter("search"))
    context = ProposerContext(evidence, harness.manifest, harness.sha, harness.files)
    client = Client()
    with ledger_scope(0.000001, tmp_path), pytest.raises(SpendLimitReached):
        LLMProposer(SURFACE_GUIDE, client=client).propose(context, 1)
    assert client.calls == 0


def test_runner_propagates_the_ledger_to_parallel_model_tasks(lab, dev, tmp_path, monkeypatch):
    """The search LLM adapter has 16 workers, so this covers context propagation."""
    from hel.core.adapter import get_adapter
    from hel.core.harness import load_harness
    from hel.evaluation.runner import evaluate

    adapter = get_adapter("search-llm")
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    previous = adapter.model_fn
    adapter.model_fn = lambda _: {
        "content": [],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }
    try:
        harness = load_harness(lab / "harnesses" / "search-llm-agent")
        with ledger_scope(1.0, tmp_path) as ledger:
            records = evaluate(harness, dev, dev.tasks[:2])
            assert len(records) == 2
            assert ledger.spent_usd > 0
    finally:
        adapter.model_fn = previous
    report = read_json(tmp_path / "spend.json")
    assert len([row for row in report["entries"] if row["state"] == "committed"]) == 2


def test_concurrent_reservations_cannot_share_the_same_remaining_budget():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from hel.control.spend import SpendLedger

    ledger = SpendLedger(1.0)
    barrier = Barrier(8)

    def worker(_):
        try:
            reservation = ledger.reserve("critic", 0.25)
        except SpendLimitReached:
            reservation = None
        barrier.wait(timeout=5)
        if reservation:
            reservation.commit(0.20, billed_usd=0.15)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))
    report = ledger.report()
    assert report["spent_usd"] == 0.8
    assert report["billed_usd"] == 0.6
    assert report["reserved_usd"] == 0
    assert sum(e["state"] == "refused" for e in report["entries"]) == 4


def test_overrun_is_visible_and_blocks_next_dispatch():
    from hel.control.spend import reserve_declared

    with ledger_scope(0.25) as ledger:
        with pytest.raises(SpendLimitReached), reserve_declared("agent.sdk", 0.25) as r:
            r.commit(0.3)
        with pytest.raises(SpendLimitReached):
            ledger.reserve("critic", 0.01)
    assert ledger.report()["cap_breached_usd"] == 0.05
    assert ledger.report()["billed_usd"] is None


def test_evolve_zero_calls_if_initial_reservation_cannot_fit(lab, tmp_path, monkeypatch):
    from hel.cli import main
    from hel.core.adapter import get_adapter

    adapter = get_adapter("search-llm")
    monkeypatch.setattr(adapter, "model_fn", lambda _: pytest.fail("provider started"))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    assert (
        main(
            [
                "evolve",
                "--harness",
                str(lab / "harnesses" / "search-llm-agent"),
                "--proposer",
                "llm",
                "--budget-usd",
                "0.0000001",
            ]
        )
        == 2
    )
    directory = next((tmp_path / "evolution").iterdir())
    assert read_json(directory / "summary.json")["rounds"] == []
    assert read_json(directory / "spend.json")["spent_usd"] == 0
    assert not list(tmp_path.glob("rounds/*/decision.json"))


def test_retry_repeat_and_cache_are_distinct(lab, dev, tmp_path, monkeypatch):
    from hel.core.adapter import get_adapter
    from hel.core.harness import load_harness
    from hel.evaluation.runner import evaluate

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    harness = load_harness(lab / "harnesses" / "search-llm-agent")
    calls = []

    def fake(request):
        calls.append(request)
        if len(calls) == 1:
            raise TimeoutError("missing usage")
        return {
            "content": [],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }

    monkeypatch.setattr(get_adapter("search-llm"), "model_fn", fake)
    with ledger_scope(1.0) as ledger:
        for _ in range(2):
            evaluate(harness, dev, dev.tasks[:1], repeat=7)
    report = ledger.report()
    assert len(calls) == 2
    assert report["unknown_bound_usd"] > 0 and report["estimated_usage_usd"] > 0
    assert report["reserved_usd"] == 0 and report["billed_usd"] is None
    assert [r["state"] for r in report["entries"]] == [
        "committed",
        "retry",
        "committed",
        "cache_hit",
    ]
    assert {r["repeat"] for r in report["entries"]} == {7}
