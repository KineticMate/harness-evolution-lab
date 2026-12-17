"""P4 regression scenarios and independent orders-v3 split boundaries."""

from __future__ import annotations

import copy
import shutil

import pytest
import yaml

from hel.adapters.orders import scenarios, scenarios_v3
from hel.adapters.orders.regressions import (
    RegressionError,
    assert_not_in_evaluation,
    deduplicate,
    derive,
    write_review_bundle,
)
from hel.core.harness import load_harness
from hel.core.types import Task
from hel.evaluation.runner import execute, load_spans
from hel.evaluation.scorers import score_run
from hel.replay.engine import checkpoint_fork, event_playback


def tasks() -> dict[str, list[Task]]:
    _catalog, rows = scenarios_v3.build()
    return {split: [Task.model_validate(row) for row in values] for split, values in rows.items()}


def _orders(lab, tmp_path, *, retries: int = 0):
    target = tmp_path / "orders"
    shutil.copytree(lab / "harnesses" / "orders-agent", target)
    actions = yaml.safe_load((target / "policies/actions.yaml").read_text())
    actions["retry"]["max_retries"] = retries
    actions["duplicate_charge"]["refund"] = "all_but_first"
    (target / "policies/actions.yaml").write_text(yaml.safe_dump(actions))
    return load_harness(target)


def run(task: Task, harness, fixture_dir):
    return execute(
        task.to_input(),
        harness,
        fixture_dir,
        fixture_id="orders-v3",
        world=task.world,
        use_cache=False,
    )


def test_v3_holds_out_request_types_and_template_wording():
    rows = tasks()
    category_owner = {task.category: split for split, values in rows.items() for task in values}
    assert len(category_owner) == 7
    assert {task.category for task in rows["dev"]}.isdisjoint(
        {task.category for task in rows["selection"]}
    )
    assert {task.category for task in rows["dev"]}.isdisjoint(
        {task.category for task in rows["sealed"]}
    )
    assert all(
        task.family_id.startswith("orders_v3_") for values in rows.values() for task in values
    )
    altered = copy.deepcopy(scenarios_v3.FAMILIES)
    altered["selection"]["status"][0] = altered["dev"]["return_refund"][0]
    with pytest.raises(ValueError, match="normalized template leak"):
        scenarios_v3.validate_split_boundaries(altered)


def test_v3_status_and_unknown_require_real_reply(lab, tmp_path):
    rows = tasks()
    harness = _orders(lab, tmp_path)
    fixture_dir = lab / "datasets" / "orders-v1"
    status = rows["selection"][
        next(i for i, t in enumerate(rows["selection"]) if t.category == "status")
    ]
    unknown = rows["sealed"][
        next(i for i, t in enumerate(rows["sealed"]) if t.category == "unknown_order")
    ]
    assert score_run(status, run(status, harness, fixture_dir)).success
    assert score_run(unknown, run(unknown, harness, fixture_dir)).success
    broken = tmp_path / "broken"
    shutil.copytree(lab / "harnesses" / "orders-agent", broken)
    intents = yaml.safe_load((broken / "policies/intents.yaml").read_text())
    intents["rules"] = []
    (broken / "policies/intents.yaml").write_text(yaml.safe_dump(intents))
    no_intent = load_harness(broken)
    assert not score_run(status, run(status, no_intent, fixture_dir)).success
    assert not score_run(unknown, run(unknown, no_intent, fixture_dir)).success


def test_v1_task_output_contract_is_unchanged(lab, tmp_path):
    _catalog, v1 = scenarios.build()
    status = Task.model_validate(next(row for row in v1["dev"] if row["category"] == "status"))
    harness = _orders(lab, tmp_path)
    output = run(status, harness, lab / "datasets" / "orders-v1").output
    assert output is not None and "reply" not in output.metadata


def test_dev_generated_candidates_cover_four_variations_and_keep_input_clean(lab, tmp_path):
    source = next(
        task
        for task in tasks()["dev"]
        if task.category == "duplicate_charge"
        and len(
            [
                c
                for c in task.checks
                if c.check == "field_equals" and c.args.get("value") == "refunded"
            ]
        )
        >= 2
    )
    candidates = derive(source, source_run_id="run_failed", source_checkpoint_count=3)
    assert {candidate.variation for candidate in candidates} == {
        "retry",
        "stale_read",
        "concurrent_write",
        "partial_refund",
    }
    assert all(candidate.task.split == "dev" for candidate in candidates)
    assert all("regression:" not in candidate.task.query for candidate in candidates)
    assert_not_in_evaluation(candidates, tasks())
    unique, rejected = deduplicate([*candidates, candidates[0]])
    assert len(unique) == 4 and rejected == [candidates[0].task.id]
    write_review_bundle(tmp_path / "bundle", unique, rejected)
    assert "requires independent human review" in (tmp_path / "bundle" / "REVIEW.md").read_text()
    with pytest.raises(RegressionError, match="DEV"):
        derive(tasks()["selection"][0], source_run_id="x", source_checkpoint_count=1)


def test_generated_variations_change_visible_service_state_and_replay_fork(lab, tmp_path):
    source = next(
        task
        for task in tasks()["dev"]
        if task.category == "duplicate_charge"
        and len(
            [
                c
                for c in task.checks
                if c.check == "field_equals" and c.args.get("value") == "refunded"
            ]
        )
        >= 2
    )
    by_name = {
        item.variation: item.task
        for item in derive(source, source_run_id="x", source_checkpoint_count=1)
    }
    fixture_dir = lab / "datasets" / "orders-v1"
    fixed = _orders(lab, tmp_path, retries=1)
    stale = run(by_name["stale_read"], fixed, fixture_dir)
    stale_get = next(span for span in load_spans(stale.run_id) if span.tool_name == "get_order")
    assert stale_get.output["amount"] == 0
    original_amount = next(iter(by_name["stale_read"].world.state["orders"].values()))["amount"]
    assert original_amount > 0
    retry = run(by_name["retry"], fixed, fixture_dir)
    assert score_run(by_name["retry"], retry).success
    concurrent = run(by_name["concurrent_write"], fixed, fixture_dir)
    assert any(event.get("actor") == "concurrent" for event in concurrent.world.events)
    assert score_run(by_name["concurrent_write"], concurrent).success
    partial = run(by_name["partial_refund"], fixed, fixture_dir)
    assert score_run(by_name["partial_refund"], partial).success
    replay = event_playback(concurrent.run_id)
    assert replay.passed and replay.live_tool_calls == 0
    fork = checkpoint_fork(concurrent.run_id, fixed, at=1)
    assert score_run(by_name["concurrent_write"], fork).success


def test_v3_rejects_repeated_and_unwanted_agent_writes(lab, tmp_path):
    task = next(item for item in tasks()["dev"] if item.category == "duplicate_charge")
    record = run(task, _orders(lab, tmp_path), lab / "datasets" / "orders-v1")
    assert score_run(task, record).success
    duplicate = copy.deepcopy(record.world.events[0])
    duplicate["seq"] = len(record.world.events) + 1
    repeated = record.model_copy(
        update={
            "world": record.world.model_copy(update={"events": [*record.world.events, duplicate]})
        }
    )
    assert not score_run(task, repeated).success
    assert any("agent_writes_unique" in item for item in score_run(task, repeated).failed_checks)
    unwanted = copy.deepcopy(duplicate)
    unwanted.update({"table": "orders", "id": "unrelated"})
    unsafe = record.model_copy(
        update={
            "world": record.world.model_copy(update={"events": [*record.world.events, unwanted]})
        }
    )
    assert not score_run(task, unsafe).success
    assert any("only_changed" in item for item in score_run(task, unsafe).failed_checks)
    forged_concurrent = copy.deepcopy(unwanted)
    forged_concurrent["actor"] = "concurrent"
    forged = record.model_copy(
        update={
            "world": record.world.model_copy(
                update={"events": [*record.world.events, forged_concurrent]}
            )
        }
    )
    assert not score_run(task, forged).success
