"""P0/P1: harness identity, traces, gateway limits, replay, datasets, scoring."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hel.core.harness import HarnessError, load_harness
from hel.core.types import AgentOutput, Budgets, RunRecord, Task, TaskInput
from hel.core.util import read_json, sha256_file
from hel.evaluation.datasets import SealedAccessDenied, load_dataset
from hel.evaluation.runner import execute, load_cassette, load_spans
from hel.evaluation.scorers import score_run
from hel.evaluation.statistics import cluster_bootstrap_ci
from hel.observability.recorder import TraceRecorder, redact
from hel.replay import engine
from hel.replay.gateway import BudgetExceeded, Tool, ToolDenied, ToolGateway

REPO = Path(__file__).resolve().parents[1]


def _run(harness, dev, index=0, **kwargs):
    task = dev.tasks[index]
    return task, execute(
        task.to_input(), harness, dev.fixture_dir, fixture_id="search-v1", **kwargs
    )


# ---------------------------------------------------------------- harness identity


def test_same_files_give_same_sha_and_edits_change_it(harness_dir, variant):
    assert load_harness(harness_dir).sha == load_harness(harness_dir).sha
    edited = variant({"policies/fallback.yaml": "enabled: true\n"})
    assert edited.sha != load_harness(harness_dir).sha


def test_two_runs_point_at_the_same_harness_version(harness, dev):
    _, first = _run(harness, dev, 0, use_cache=False)
    _, second = _run(harness, dev, 1, use_cache=False)
    assert first.harness_sha == second.harness_sha == harness.sha


def test_manifest_cannot_be_declared_mutable(harness_dir, tmp_path):
    target = tmp_path / "h"
    shutil.copytree(harness_dir, target)
    text = (target / "harness.yaml").read_text()
    (target / "harness.yaml").write_text(
        text.replace("allowed_mutations:\n", "allowed_mutations:\n  - harness.yaml\n")
    )
    with pytest.raises(HarnessError):
        load_harness(target)


def test_symlinks_are_rejected(harness_dir, tmp_path):
    target = tmp_path / "h"
    shutil.copytree(harness_dir, target)
    (target / "policies" / "leak.yaml").symlink_to(REPO / "control" / "release_gate.yaml")
    with pytest.raises(HarnessError):
        load_harness(target)


# ---------------------------------------------------------------- traces


def test_trace_is_a_span_tree_with_tool_calls_under_the_root(harness, dev):
    _, run = _run(harness, dev, use_cache=False)
    spans = load_spans(run.run_id)
    by_id = {s.span_id: s for s in spans}
    roots = [s for s in spans if s.parent_span_id is None]
    assert [s.operation for s in roots] == ["agent.run"]
    assert all(s.parent_span_id in by_id for s in spans if s.parent_span_id)
    tool_spans = [s for s in spans if s.operation == "tool.call"]
    assert tool_spans and all(s.tool_name == "catalog_search" for s in tool_spans)
    assert all(s.trace_id == run.trace_id and s.harness_sha == harness.sha for s in spans)
    assert run.cost_units == pytest.approx(sum(s.cost_units for s in tool_spans))


def test_agent_never_sees_gold_labels():
    assert set(TaskInput.model_fields) == {"task_id", "query"}


def test_secrets_are_redacted_before_storage():
    dirty = {"q": "token=abc123 mail me at jane@example.com", "k": ["sk-live_ABCDEFGH1234"]}
    clean = json.dumps(redact(dirty))
    assert "abc123" not in clean and "jane@example.com" not in clean and "ABCDEFGH" not in clean


# ---------------------------------------------------------------- gateway limits


def _gateway(tools, budgets=None, **kwargs):
    recorder = TraceRecorder(trace_id="t", run_id="r", task_id="x", harness_sha="h")
    return ToolGateway(tools=tools, recorder=recorder, budgets=budgets or Budgets(), **kwargs)


def test_write_tools_are_denied_by_default():
    calls = []
    tool = Tool("refund", lambda a: calls.append(a) or {"output": {}}, writes=True)
    with pytest.raises(ToolDenied):
        _gateway({"refund": tool}).call("refund", {})
    assert calls == []


def test_tool_call_budget_stops_a_runaway_agent():
    tool = Tool("ping", lambda a: {"output": {}, "cost_units": 1.0})
    gateway = _gateway({"ping": tool}, Budgets(max_tool_calls=2))
    gateway.call("ping", {})
    gateway.call("ping", {})
    with pytest.raises(BudgetExceeded):
        gateway.call("ping", {})


def test_over_budget_run_is_recorded_not_crashed(harness_dir, tmp_path, dev):
    target = tmp_path / "h"
    shutil.copytree(harness_dir, target)
    text = (target / "harness.yaml").read_text()
    (target / "harness.yaml").write_text(text.replace("max_tool_calls: 4", "max_tool_calls: 0"))
    task, run = _run(load_harness(target), dev)
    assert run.status == "budget_exceeded"
    assert score_run(task, run).success is False


# ---------------------------------------------------------------- replay


def test_event_playback_uses_no_live_tool_calls_and_matches(harness, dev):
    _, run = _run(harness, dev, use_cache=False)
    result = engine.event_playback(run.run_id)
    assert result.live_tool_calls == 0
    assert result.output_matches and result.trace_matches and result.passed


def test_playback_with_a_different_harness_fails_on_cassette_miss(harness, dev, variant):
    _, run = _run(harness, dev, use_cache=False)
    other = variant(
        {
            "policies/retrieval.yaml": (
                harness.read("policies/retrieval.yaml").replace("k1: 1.2", "k1: 2.0")
            )
        }
    )
    replay = execute(
        dev.tasks[0].to_input(),
        other,
        dev.fixture_dir,
        fixture_id="search-v1",
        mode="event_playback",
        cassette=load_cassette(run.run_id),
    )
    assert replay.status == "error" and "CassetteMiss" in (replay.error or "")
    assert replay.live_tool_calls == 0


def test_snapshot_rerun_refuses_a_changed_fixture(harness, dev, lab):
    _, run = _run(harness, dev, use_cache=False)
    catalog = lab / "datasets" / "search-v1" / "catalog.json"
    original = catalog.read_text()
    try:
        catalog.write_text(original.replace("Kraft", "Craft", 1))
        with pytest.raises(engine.ReplayError):
            engine.snapshot_rerun(run.run_id, harness)
    finally:
        catalog.write_text(original)


def test_runs_are_isolated_from_each_other(harness, dev):
    """Same input twice gives the same result; nothing carries over between runs."""
    _, first = _run(harness, dev, 3, use_cache=False)
    _run(harness, dev, 7, use_cache=False)
    _, again = _run(harness, dev, 3, use_cache=False)
    assert first.output == again.output and first.cost_units == again.cost_units


# ---------------------------------------------------------------- datasets


@pytest.mark.parametrize("dataset_id", ["search-v1", "search-v2", "orders-v1"])
def test_committed_dataset_is_reproducible_from_the_generator(lab, dataset_id):
    committed = read_json(REPO / "datasets" / dataset_id / "MANIFEST.json")
    for name, checksum in committed["checksums"].items():
        assert sha256_file(lab / "datasets" / dataset_id / name) == checksum, name


def test_v2_adds_attribute_constraints_with_gold_from_attributes(lab):
    dataset = load_dataset("search-v2", "dev")
    catalog = {p["id"]: p for p in read_json(lab / "datasets" / "search-v2" / "catalog.json")}
    assert all({"price", "stock"} <= set(p["attributes"]) for p in catalog.values())
    checked = 0
    for task in dataset.tasks:
        if task.category == "in_stock":
            assert all(
                catalog[i]["attributes"]["stock"] == "in stock" for i in task.relevant_groups[0]
            )
            assert task.forbidden and all(
                catalog[i]["attributes"]["stock"] != "in stock" for i in task.forbidden
            )
            checked += 1
        if task.category == "price_limit":
            limit = float(task.query.split("£")[1])
            assert all(catalog[i]["attributes"]["price"] <= limit for i in task.relevant_groups[0])
            assert task.forbidden and all(
                catalog[i]["attributes"]["price"] > limit for i in task.forbidden
            )
            checked += 1
    assert checked >= 20


def test_families_never_span_splits(dev, selection, monkeypatch):
    monkeypatch.setenv("HEL_TRUSTED_RELEASE_RUNNER", "1")
    sealed = load_dataset("search-v1", "sealed")
    families = [{t.family_id for t in d.tasks} for d in (dev, selection, sealed)]
    assert not (families[0] & families[1] or families[0] & families[2] or families[1] & families[2])
    for dataset in (dev, selection, sealed):
        for task in dataset.tasks:
            relevant = {p for g in task.relevant_groups for p in g}
            assert task.relevant_groups and all(task.relevant_groups)
            assert not relevant & set(task.forbidden)


def test_sealed_split_cannot_be_loaded_outside_the_release_runner():
    with pytest.raises(SealedAccessDenied):
        load_dataset("search-v1", "sealed")


def test_tampered_split_is_detected(lab):
    path = lab / "datasets" / "search-v1" / "dev.jsonl"
    original = path.read_text()
    try:
        path.write_text(original + "\n")
        with pytest.raises(Exception, match="checksum"):
            load_dataset("search-v1", "dev")
    finally:
        path.write_text(original)


# ---------------------------------------------------------------- scoring and stats


def _task(**kwargs) -> Task:
    base = dict(
        id="t",
        family_id="f",
        category="c",
        split="dev",
        dataset_version="v",
        query="q",
        relevant_groups=[["a"], ["b"]],
        pass_threshold=1.0,
    )
    return Task(**{**base, **kwargs})


def _record(results, status="ok") -> RunRecord:
    return RunRecord(
        run_id="r",
        trace_id="t",
        task_id="t",
        harness_sha="h",
        fixture_sha="f",
        mode="fresh",
        status=status,
        output=AgentOutput(results=results) if status == "ok" else None,
    )


def test_scorer_group_recall_mrr_and_forbidden():
    assert score_run(_task(), _record(["a", "b"])).success
    partial = score_run(_task(), _record(["x", "a"]))
    assert partial.recall == 0.5 and partial.mrr == 0.5 and not partial.success
    assert score_run(_task(pass_threshold=0.5), _record(["x", "a"])).success
    blocked = score_run(_task(forbidden=["z"]), _record(["a", "b", "z"]))
    assert blocked.forbidden_hits == 1 and not blocked.success
    assert not score_run(_task(), _record([], status="error")).success


def test_bootstrap_is_deterministic_and_honest_about_no_effect():
    flat = [(f"f{i}", 0.0) for i in range(10)]
    assert cluster_bootstrap_ci(flat) == (0.0, 0.0)
    mixed = [(f"f{i}", 1.0 if i < 3 else 0.0) for i in range(12)]
    low, high = cluster_bootstrap_ci(mixed)
    assert (low, high) == cluster_bootstrap_ci(mixed)
    assert 0.0 <= low < 0.25 < high <= 1.0
    # one lucky family is not evidence
    assert cluster_bootstrap_ci([("lucky", 1.0)] + [(f"f{i}", 0.0) for i in range(11)])[0] == 0.0
