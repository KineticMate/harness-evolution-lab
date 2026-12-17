"""Integration checks with the real orders twin and an intentionally faulty tool."""

from examples.runtime_orders import run_demo


def test_only_committed_cancellation_passes() -> None:
    actual = run_demo()
    false = run_demo(faulty=True)
    assert actual["status"] == "VERIFIED"
    assert actual["writes"] == 1
    assert false["status"] == "REJECTED"
    assert false["writes"] == 0
    for report in (actual, false):
        assert report["calls"] == ["get_order", "cancel_order"]
        assert report["omitted"] == [["history"], ["history"]]
        first, second = report["context_chars"]
        assert 0 < first < second <= 1024


def test_paid_order_is_out_of_scope_even_if_service_allows_cancel() -> None:
    report = run_demo(status="paid")
    assert report["calls"] == ["get_order"]
    assert report["status"] == "REJECTED"
    assert report["writes"] == 0


def test_context_overflow_stops_before_write() -> None:
    initial = run_demo(max_chars=20)
    assert initial["status"] == "PLANNING_FAILED"
    assert initial["calls"] == []
    partial = run_demo(max_chars=run_demo()["context_chars"][0])
    assert partial["status"] == "PLANNING_FAILED"
    assert partial["calls"] == ["get_order"]
    assert partial["writes"] == 0
