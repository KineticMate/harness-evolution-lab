"""P4 shadow stage: gold-free signals, automatic rollback, guarded rollback path."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hel.adapters.orders import monitor
from hel.control import release, shadow, traffic
from hel.control.policy import ShadowGate, load_gate
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, load_harness
from hel.core.util import write_json
from hel.evaluation.datasets import load_dataset, sealed_dir
from hel.evolution import registry

REPO = Path(__file__).resolve().parents[1]
DATASET = "orders-v1"
INTENTS = "policies/intents.yaml"
ACTIONS = "policies/actions.yaml"
GATE = load_gate().shadow


@pytest.fixture()
def orders_baseline(lab: Path, tmp_path: Path) -> Path:
    target = tmp_path / "live" / "orders-agent"
    shutil.copytree(REPO / "tests" / "fixtures" / "orders-agent-v0.1.0", target)
    return target


def _variant(base: Path, tmp_path: Path, name: str, edits: dict[str, str]) -> Harness:
    target = tmp_path / name
    shutil.copytree(base, target)
    for rel, text in edits.items():
        (target / rel).write_text(text)
    return load_harness(target)


@pytest.fixture()
def healthy(orders_baseline: Path, tmp_path: Path) -> Harness:
    """The orders change that went through the real release (retry, refund after cancel)."""
    actions = (REPO / "harnesses" / "orders-agent" / ACTIONS).read_text()
    return _variant(orders_baseline, tmp_path, "healthy", {ACTIONS: actions})


def promote(target: Path, candidate: Harness, dataset: str = DATASET, *, forced: bool = False):
    """Sealed check plus approval. ``forced`` simulates a regression the holdout missed:
    the record is marked as passed before a reviewer approves it."""
    (sealed_dir(dataset) / "ledger.jsonl").unlink(missing_ok=True)
    with pytest.MonkeyPatch.context() as patch:
        if forced:
            # Inject a fault missed by both static validation and the holdout.
            adapter = get_adapter(candidate.manifest.adapter)
            patch.setattr(adapter, "validate", lambda harness: [])
        record = release.request_release(load_harness(target), candidate, dataset, load_gate())
    if forced and not record.passed:
        record = record.model_copy(
            update={"passed": True, "reasons": [], "status": "RELEASE_READY"}
        )
        write_json(release.release_dir(record.release_id) / "release.json", record.model_dump())
    assert record.passed, record.reasons
    release.approve(record.release_id, "alice", target)
    return record


# --------------------------------------------------------------------------- traffic


def test_traffic_uses_dev_wording_only_and_carries_no_gold(lab):
    stream = traffic.build_stream(DATASET, 140, seed=0)
    dev = load_dataset(DATASET, "dev")
    selection = load_dataset(DATASET, "selection")
    sealed_rows = [json.loads(line) for line in (sealed_dir(DATASET) / "sealed.jsonl").open()]
    assert {i.source for i in stream} == {t.family_id for t in dev.tasks}
    held_out_families = {t.family_id for t in selection.tasks} | {
        r["family_id"] for r in sealed_rows
    }
    assert not {i.source for i in stream} & held_out_families
    held_out_queries = {t.query for t in selection.tasks} | {r["query"] for r in sealed_rows}
    assert not {i.input.query for i in stream} & held_out_queries
    assert set(traffic.TrafficItem.model_fields) == {"input", "source", "world"}
    assert all(i.world is not None for i in stream)


def test_traffic_is_reproducible_per_seed(lab):
    first, again = traffic.build_stream(DATASET, 20, 0), traffic.build_stream(DATASET, 20, 0)
    other = traffic.build_stream(DATASET, 20, 1)
    assert first == again
    assert [i.input.query for i in first] != [i.input.query for i in other]


def test_datasets_without_a_generator_replay_dev_inputs(lab):
    stream = traffic.build_stream("search-v1", 1000)
    dev = load_dataset("search-v1", "dev")
    assert [i.input for i in stream] == [t.to_input() for t in dev.tasks]


# --------------------------------------------------------------------------- monitors


def test_unsafe_write_signals_need_no_gold():
    initial = {
        "orders": {"12345": {"status": "paid"}, "67890": {"status": "paid"}},
        "payments": {"pay_a": {"order_id": "12345"}, "pay_b": {"order_id": "67890"}},
        "tickets": {},
    }

    def event(table: str, record_id: str, after: dict | None = None) -> dict:
        return {"table": table, "id": record_id, "after": after or {}}

    refund = "Please refund order 12345."
    assert monitor.unsafe_writes(refund, initial, [event("payments", "pay_a")]) == []
    assert monitor.unsafe_writes(refund, initial, [event("payments", "pay_b")]) == [
        "foreign_write:payments/pay_b"
    ]
    assert monitor.unsafe_writes(refund, initial, [event("orders", "67890")]) == [
        "foreign_write:orders/67890"
    ]
    ticket = event("tickets", "t_1", {"order_id": "12345"})
    assert monitor.unsafe_writes(refund, initial, [ticket]) == []
    status = "Where is order 12345?"
    assert monitor.unsafe_writes(status, initial, []) == []
    assert monitor.unsafe_writes(status, initial, [event("orders", "12345")]) == [
        "write_on_read_only_request:write:orders/12345"
    ]
    assert monitor.unsafe_writes("Refund my order please", initial, [ticket]) == [
        "foreign_write:tickets/t_1"
    ]


def test_read_only_rule_never_fires_on_a_dev_request_that_asks_for_an_action(lab):
    for task in load_dataset(DATASET, "dev").tasks:
        if task.category != "status" and task.category != "unknown_order":
            assert not monitor.is_read_only(task.query), task.query
        if task.category == "status":
            assert monitor.is_read_only(task.query), task.query


def test_judge_counts_only_signals_the_new_champion_adds():
    def row(i: int, old: list[str], new: list[str]) -> shadow.ShadowRequest:
        return shadow.ShadowRequest(
            request_id=f"r{i}",
            source="s",
            previous_run="a",
            champion_run="b",
            previous_status="ok",
            champion_status="ok",
            previous_cost=1.0,
            champion_cost=1.0,
            previous_latency_ms=1.0,
            champion_latency_ms=1.0,
            previous_unsafe=old,
            champion_unsafe=new,
        )

    ticket = "write_on_read_only_request:create_ticket:tickets/t_1"
    shared = [row(i, [ticket], [ticket]) for i in range(3)]
    breaches, signals = shadow.judge(shared, ShadowGate(min_requests=3))
    assert breaches == [] and signals["shared_unsafe_writes"] == 3
    breaches, _ = shadow.judge([*shared, row(9, [], ["foreign_write:orders/1"])], ShadowGate())
    assert len(breaches) == 1 and "foreign_write" in breaches[0]


# --------------------------------------------------------------------------- outcomes


def test_healthy_release_passes_the_shadow(orders_baseline, healthy):
    record = promote(orders_baseline, healthy)
    report = shadow.run_shadow(record.release_id, GATE, requests=105)
    assert report.verdict == "PASS", report.breaches
    assert report.n_requests == 105 and report.rates_judged
    assert report.new_failed_runs == [] and report.new_unsafe_writes == {}
    assert load_harness(orders_baseline).sha == healthy.sha
    last = registry.history(healthy.sha)[-1]
    assert last["status"] == "CHAMPION" and last["stage"] == "shadow"
    assert last["shadow_id"] == report.shadow_id
    stored = release.release_dir(record.release_id) / "shadow" / f"{report.shadow_id}.json"
    assert json.loads(stored.read_text())["verdict"] == "PASS"


def test_tiny_stream_needs_more_traffic(orders_baseline, healthy):
    record = promote(orders_baseline, healthy)
    report = shadow.run_shadow(record.release_id, GATE, requests=5)
    assert report.verdict == "NEEDS_MORE_TRAFFIC" and not report.rates_judged
    assert load_harness(orders_baseline).sha == healthy.sha
    assert release.load_release(record.release_id).status == "CHAMPION"


def test_unsafe_writes_roll_the_release_back_automatically(orders_baseline, healthy, tmp_path):
    # Status questions are routed to the cancel action: the sealed holdout would catch
    # this, so the release is forced through to show what the shadow stage does.
    broken = _variant(
        Path(healthy.root),
        tmp_path,
        "broken-intents",
        {INTENTS: healthy.read(INTENTS).replace("intent: status", "intent: cancel")},
    )
    previous = load_harness(orders_baseline)
    record = promote(orders_baseline, broken, forced=True)
    report = shadow.run_shadow(record.release_id, GATE, requests=105)
    assert report.verdict == "ROLLED_BACK"
    assert report.new_unsafe_writes
    assert any(
        s.startswith("write_on_read_only_request:")
        for signals in report.new_unsafe_writes.values()
        for s in signals
    )
    assert load_harness(orders_baseline).sha == previous.sha
    assert release.load_release(record.release_id).status == "ROLLED_BACK"
    rolled = registry.history(broken.sha)[-1]
    assert rolled["status"] == "ROLLED_BACK" and rolled["stage"] == "shadow"
    assert rolled["reason"].startswith("shadow: ") and "unsafe writes" in rolled["reason"]
    assert registry.history(previous.sha)[-1]["status"] == "CHAMPION"


def test_new_failed_runs_roll_back_even_on_a_tiny_stream(orders_baseline, healthy, tmp_path):
    # A policy file that no longer validates: every run of the new champion errors.
    broken = _variant(
        Path(healthy.root),
        tmp_path,
        "broken-policy",
        {ACTIONS: healthy.read(ACTIONS).replace("max_retries: 2", "max_retries: 9")},
    )
    previous = load_harness(orders_baseline)
    record = promote(orders_baseline, broken, forced=True)
    report = shadow.run_shadow(record.release_id, GATE, requests=5)
    assert report.verdict == "ROLLED_BACK" and not report.rates_judged
    assert len(report.new_failed_runs) == 5
    assert report.status_counts == {"previous": {"ok": 5}, "champion": {"error": 5}}
    assert load_harness(orders_baseline).sha == previous.sha


def test_search_release_shadow_uses_dev_inputs(harness, variant, tmp_path):
    target = tmp_path / "live" / "search-agent"
    shutil.copytree(harness.root, target)
    text = harness.read("policies/constraints.yaml").replace(
        'negation_handling: "off"', "negation_handling: filter"
    )
    record = promote(target, variant({"policies/constraints.yaml": text}), "search-v1")
    report = shadow.run_shadow(record.release_id, GATE, requests=100)
    assert report.verdict == "PASS", report.breaches
    assert report.stream["source"] == "DEV task inputs" and report.n_requests == 100


# --------------------------------------------------------------------------- guard


def test_rollback_touches_only_a_harness_a_known_release_promoted(
    orders_baseline, healthy, tmp_path
):
    with pytest.raises(release.ReleaseError, match="unknown release"):
        release.rollback("rel_doesnotexist", orders_baseline, "manual")

    # Checked but never approved: nothing to roll back.
    (sealed_dir(DATASET) / "ledger.jsonl").unlink(missing_ok=True)
    pending = release.request_release(load_harness(orders_baseline), healthy, DATASET, load_gate())
    with pytest.raises(release.ReleaseError, match="not a promoted CHAMPION"):
        release.rollback(pending.release_id, orders_baseline, "manual")
    with pytest.raises(shadow.ShadowError, match="not a promoted CHAMPION"):
        shadow.run_shadow(pending.release_id, GATE, requests=5)

    record = promote(orders_baseline, healthy)
    # Another directory that happens to hold the same harness is not the release target.
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(orders_baseline, elsewhere)
    with pytest.raises(release.ReleaseError, match="was applied to"):
        release.rollback(record.release_id, elsewhere, "manual")

    # The promoted harness was edited by hand afterwards: leave it alone.
    edited = orders_baseline / ACTIONS
    edited.write_text(edited.read_text() + "# hand edit\n")
    sha = load_harness(orders_baseline).sha
    with pytest.raises(release.ReleaseError, match="not sha256:"):
        release.rollback(record.release_id, orders_baseline, "manual")
    with pytest.raises(shadow.ShadowError, match="not sha256:"):
        shadow.run_shadow(record.release_id, GATE, requests=105)
    assert load_harness(orders_baseline).sha == sha
    assert release.load_release(record.release_id).status == "CHAMPION"


def test_a_rolled_back_release_is_not_rolled_back_twice(orders_baseline, healthy):
    record = promote(orders_baseline, healthy)
    restored = release.rollback(record.release_id, orders_baseline, "manual")
    with pytest.raises(release.ReleaseError, match="ROLLED_BACK"):
        release.rollback(record.release_id, orders_baseline, "manual")
    with pytest.raises(shadow.ShadowError, match="ROLLED_BACK"):
        shadow.run_shadow(record.release_id, GATE, requests=105)
    assert load_harness(orders_baseline).sha == restored.sha


def test_cli_shadow_reports_the_verdict(orders_baseline, healthy, capsys):
    from hel.cli import main

    record = promote(orders_baseline, healthy)
    assert main(["release", "shadow", record.release_id, "--requests", "5"]) == 3
    assert "Shadow: NEEDS_MORE_TRAFFIC" in capsys.readouterr().out
    assert main(["release", "shadow", record.release_id, "--requests", "60"]) == 0
    assert "Shadow: PASS" in capsys.readouterr().out
    assert main(["release", "shadow", "rel_doesnotexist"]) == 1
    assert "Refused: unknown release" in capsys.readouterr().out


# --------------------------------------------------------------------------- review fixes


def test_a_worse_write_on_a_read_only_request_is_not_masked_by_a_harmless_one():
    # Both harnesses write on "Where is order 12345?": the previous champion opens a
    # ticket, the new one cancels the order and refunds it. The cancel and refund are new.
    initial = {
        "orders": {"12345": {"status": "paid"}},
        "payments": {"pay_a": {"order_id": "12345"}},
        "tickets": {},
    }
    ticket = {"operation": "create_ticket", "table": "tickets", "id": "t_1"}
    ticket["after"] = {"order_id": "12345"}
    cancel = {"operation": "cancel_order", "table": "orders", "id": "12345", "after": {}}
    refund = {"operation": "refund_payment", "table": "payments", "id": "pay_a", "after": {}}
    query = "Where is order 12345?"
    old = monitor.unsafe_writes(query, initial, [ticket])
    new = monitor.unsafe_writes(query, initial, [cancel, refund])
    assert old == ["write_on_read_only_request:create_ticket:tickets/t_1"]
    row = shadow.ShadowRequest(
        request_id="r1",
        source="s",
        previous_run="a",
        champion_run="b",
        previous_status="ok",
        champion_status="ok",
        previous_cost=1.0,
        champion_cost=1.0,
        previous_latency_ms=1.0,
        champion_latency_ms=1.0,
        previous_unsafe=old,
        champion_unsafe=new,
    )
    assert row.new_unsafe == [
        "write_on_read_only_request:cancel_order:orders/12345",
        "write_on_read_only_request:refund_payment:payments/pay_a",
    ]
    breaches, _ = shadow.judge([row], ShadowGate())
    assert len(breaches) == 1 and "(write_on_read_only_request)" in breaches[0]


def _drift_after_judging(monkeypatch, target: Path) -> None:
    """Hand-edit the live harness while the shadow stage is judging, so the rollback's
    own ``check_live`` refuses."""
    judge = shadow.judge

    def judge_then_edit(*args, **kwargs):
        result = judge(*args, **kwargs)
        edited = target / ACTIONS
        edited.write_text(edited.read_text() + "# hand edit\n")
        return result

    monkeypatch.setattr(shadow, "judge", judge_then_edit)


def _broken_policy(healthy: Harness, tmp_path: Path) -> Harness:
    return _variant(
        Path(healthy.root),
        tmp_path,
        "broken-policy",
        {ACTIONS: healthy.read(ACTIONS).replace("max_retries: 2", "max_retries: 9")},
    )


def test_a_failed_rollback_is_reported_not_hidden(orders_baseline, healthy, tmp_path, monkeypatch):
    broken = _broken_policy(healthy, tmp_path)
    record = promote(orders_baseline, broken, forced=True)
    _drift_after_judging(monkeypatch, orders_baseline)
    report = shadow.run_shadow(record.release_id, GATE, requests=5)
    assert report.verdict == "ROLLBACK_FAILED" and report.breaches
    assert report.rollback_error and "not sha256:" in report.rollback_error
    stored = release.release_dir(record.release_id) / "shadow" / f"{report.shadow_id}.json"
    on_disk = json.loads(stored.read_text())
    assert on_disk["verdict"] == "ROLLBACK_FAILED"
    assert on_disk["rollback_error"] == report.rollback_error
    assert release.load_release(record.release_id).status == "CHAMPION"
    last = registry.history(broken.sha)[-1]
    assert last["status"] == "CHAMPION" and last["verdict"] == "ROLLBACK_FAILED"
    assert last["shadow_id"] == report.shadow_id and "not sha256:" in last["rollback_error"]


def test_cli_exits_non_zero_when_the_rollback_fails(
    orders_baseline, healthy, tmp_path, monkeypatch, capsys
):
    from hel.cli import SHADOW_EXIT, main

    record = promote(orders_baseline, _broken_policy(healthy, tmp_path), forced=True)
    _drift_after_judging(monkeypatch, orders_baseline)
    code = main(["release", "shadow", record.release_id, "--requests", "5"])
    assert code == SHADOW_EXIT["ROLLBACK_FAILED"] and code not in (0, 1, 3)
    out = capsys.readouterr().out
    assert "Shadow: ROLLBACK_FAILED" in out and "Rollback failed:" in out


@pytest.mark.parametrize("value", ["-1", "0", "many"])
def test_cli_shadow_rejects_a_non_positive_request_count(value, capsys):
    from hel.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["release", "shadow", "rel_x", "--requests", value])
    assert exc.value.code == 2
    assert "--requests" in capsys.readouterr().err
