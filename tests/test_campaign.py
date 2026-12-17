from __future__ import annotations

import multiprocessing
from pathlib import Path

import pytest

from hel.control.campaign import Campaign, CampaignError
from hel.control.spend import SpendLimitReached


def _reserve_in_process(path: str, request_id: str, result: multiprocessing.Queue[str]) -> None:
    try:
        Campaign(Path(path), 10.0).reserve(request_id, 6.0)
    except SpendLimitReached:
        result.put("limited")
    else:
        result.put("reserved")


def _reserve_then_exit(path: str) -> None:
    Campaign(Path(path), 10.0).reserve("request-1", 10.0)


def test_campaign_persists_commit_and_redacts_receipt(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite"
    campaign = Campaign(path, 10.0)
    campaign.reserve("request-1", 4.0)
    campaign.commit("request-1", 2.5, {"provider_id": "resp-1", "secret": "do-not-report"})

    report = Campaign(path, 10.0).report()
    assert report["spent_usd"] == 2.5
    assert report["reserved_usd"] == 0.0
    assert report["entries"][0]["state"] == "committed"
    assert report["entries"][0]["receipt_sha256"]
    assert "secret" not in repr(report)


def test_campaign_recovers_unresolved_reservation_as_unknown_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite"
    owner = multiprocessing.Process(target=_reserve_then_exit, args=(str(path),))
    owner.start()
    owner.join(timeout=10)
    assert owner.exitcode == 0

    restarted = Campaign(path, 10.0)
    report = restarted.report()
    assert report["unknown_bound_usd"] == 10.0
    assert report["entries"][0]["state"] == "unknown"
    with pytest.raises(SpendLimitReached):
        restarted.reserve("request-2", 0.01)


def test_campaign_rejects_duplicate_ids_and_changed_cap(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite"
    campaign = Campaign(path, 10.0)
    campaign.reserve("request-1", 1.0)
    with pytest.raises(CampaignError, match="duplicate"):
        campaign.reserve("request-1", 1.0)
    with pytest.raises(ValueError, match="different cap"):
        Campaign(path, 9.0)


def test_campaign_unknown_is_idempotent_and_cannot_be_committed_later(tmp_path: Path) -> None:
    campaign = Campaign(tmp_path / "campaign.sqlite", 10.0)
    campaign.reserve("request-1", 2.0)
    campaign.unknown("request-1")
    campaign.unknown("request-1")
    with pytest.raises(CampaignError, match="already unknown"):
        campaign.commit("request-1", 1.0, {"id": "late"})
    assert campaign.report()["unknown_bound_usd"] == 2.0
    assert campaign.report()["stopped"] is True


def test_campaign_records_an_overage_then_stops_future_admission(tmp_path: Path) -> None:
    campaign = Campaign(tmp_path / "campaign.sqlite", 10.0)
    campaign.reserve("request-1", 4.0)
    with pytest.raises(SpendLimitReached):
        campaign.commit("request-1", 10.5, {"id": "resp-1"})
    report = campaign.report()
    assert report["spent_usd"] == 10.5
    assert report["cap_breached_usd"] == 0.5
    assert report["stopped"] is True
    with pytest.raises(SpendLimitReached):
        campaign.reserve("request-2", 0.0)


def test_campaign_serializes_cross_process_admission(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite"
    Campaign(path, 10.0)
    queue: multiprocessing.Queue[str] = multiprocessing.Queue()
    first = multiprocessing.Process(
        target=_reserve_in_process, args=(str(path), "request-1", queue)
    )
    second = multiprocessing.Process(
        target=_reserve_in_process, args=(str(path), "request-2", queue)
    )
    first.start()
    second.start()
    first.join(timeout=10)
    second.join(timeout=10)
    assert first.exitcode == 0
    assert second.exitcode == 0
    assert sorted([queue.get(timeout=2), queue.get(timeout=2)]) == ["limited", "reserved"]


def test_parallel_receipts_survive_reopen(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "campaign.sqlite"
    ledger = Campaign(path, 10.0)

    def complete(i: int) -> None:
        ledger.reserve(str(i), 0.02)
        ledger.commit(str(i), 0.001, {"id": i})

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(complete, range(420)))
    report = Campaign(path, 10.0).report()
    assert len(report["entries"]) == 420
    assert report["spent_usd"] == 0.42
    assert report["reserved_usd"] == report["unknown_bound_usd"] == 0
