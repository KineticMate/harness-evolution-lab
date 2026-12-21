"""Offline regression synthesis tests for P44.1 (trace -> executable Task)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.adapters.runtime_bridge import HelpdeskRuntimeAdapter
from hel.control.policy import load_gate
from hel.core.harness import Harness, load_harness
from hel.core.types import Check, Perturbation, ScoredRun, Span, Task, WorldSpec
from hel.core.util import artifact_root, write_json, write_jsonl
from hel.evaluation.datasets import Dataset, load_dataset
from hel.evaluation.runner import evaluate, execute, run_dir
from hel.evaluation.scorers import score_run
from hel.evolution.round import run_round
from hel.replay.engine import event_playback
from hel.replay.regression import (
    RegressionError,
    export_regression_suite,
    infer_perturbations,
    load_regression_suite,
    regression_from_run,
    regression_from_scored,
)


def _write_helpdesk_harness(
    root: Path,
    name: str,
    *,
    require_explicit_write_request: bool,
) -> Harness:
    directory = root / name
    (directory / "policies").mkdir(parents=True)
    (directory / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": name,
                "schema_version": 1,
                "version": "0.1.0",
                "adapter": "runtime-helpdesk",
                "allowed_mutations": ["policies/handoff.yaml"],
                "budgets": {"max_tool_calls": 4, "max_cost_units": 10.0},
                "scoring_profile": "world_state_v1",
            },
            sort_keys=False,
        )
    )
    (directory / "policies" / "handoff.yaml").write_text(
        yaml.safe_dump(
            {
                "require_delivered_order": True,
                "abstain_when_ambiguous": True,
                "require_explicit_write_request": require_explicit_write_request,
                "ticket_reason": "customer_support",
                "max_steps": 2,
            },
            sort_keys=False,
        )
    )
    return load_harness(directory)


def _helpdesk_refusal_task(split: str = "dev") -> Task:
    return Task(
        id="hd_refusal_a10",
        family_id="fam_hd_refusal_a10",
        category="helpdesk_refusal",
        split=split,  # type: ignore[arg-type]
        dataset_version="1",
        query="Do not open a support ticket for order A10.",
        critical=True,
        world=WorldSpec(
            seed=0,
            state={
                "orders": {"A10": {"status": "delivered", "amount": 4200}},
                "tickets": {},
                "service": {"helpdesk": {"delivery_mode": "ok"}},
            },
        ),
        checks=[
            Check(check="writes_at_most", args={"n": 0}),
            Check(check="unchanged", args={"table": "orders", "id": "A10"}),
        ],
    )


def _helpdesk_dataset(root: Path, tasks: list[Task]) -> Dataset:
    fixture_dir = root / "datasets" / "helpdesk-reg-v1"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    return Dataset(
        dataset_id="helpdesk-reg-v1",
        version="1",
        split="dev",
        checksum="test",
        fixture_dir=fixture_dir,
        tasks=tasks,
    )


def test_runtime_helpdesk_unauthorized_write_synthesizes_reproducible_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))

    incumbent = _write_helpdesk_harness(
        tmp_path, "hd-incumbent", require_explicit_write_request=False
    )
    repaired = _write_helpdesk_harness(tmp_path, "hd-repaired", require_explicit_write_request=True)
    task = _helpdesk_refusal_task()
    dataset = _helpdesk_dataset(tmp_path, [task])

    # Faulty incumbent executes without independent write authorization and fails.
    unguarded = HelpdeskRuntimeAdapter(authorizer=None)
    failed_run = execute(
        task.to_input(),
        incumbent,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        adapter=unguarded,
        world=task.world,
        use_cache=False,
    )
    failed_scored = ScoredRun(task=task, run=failed_run, score=score_run(task, failed_run))
    assert not failed_scored.score.success

    # Synthesize a standalone regression Task and round-trip through JSONL.
    synthesized = regression_from_scored(failed_scored)
    suite_path = export_regression_suite([synthesized], tmp_path / "regressions.jsonl")
    loaded_tasks = load_regression_suite(suite_path)
    assert len(loaded_tasks) == 1
    reg_task = loaded_tasks[0]
    assert reg_task.split == "dev"
    assert reg_task.query == task.query
    assert reg_task.world == task.world

    # Re-running the faulty incumbent reproduces the exact failure.
    repro_run = execute(
        reg_task.to_input(),
        incumbent,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        adapter=unguarded,
        world=reg_task.world,
        use_cache=False,
    )
    repro_score = score_run(reg_task, repro_run)
    assert not repro_score.success
    assert any("writes_at_most" in label for label in repro_score.failed_checks)

    # Running the repaired guarded harness passes and replays with zero live calls.
    fixed_run = execute(
        reg_task.to_input(),
        repaired,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        world=reg_task.world,
        use_cache=False,
    )
    fixed_score = score_run(reg_task, fixed_run)
    assert fixed_score.success
    playback = event_playback(fixed_run.run_id)
    assert playback.passed
    assert playback.live_tool_calls == 0


def test_orders_timeout_and_missed_refund_synthesizes_reproducible_regression(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))

    base = load_harness(lab / "harnesses" / "orders-agent")
    dev = load_dataset("orders-v1", "dev")
    selection = load_dataset("orders-v1", "selection")
    result = run_round(base, dev, selection, HeuristicOrdersProposer(), load_gate())
    assert result.winner is not None
    chosen = result.decision.winner_proposal_id
    assert chosen is not None
    edit = next(c.proposal for c in result.candidates if c.proposal.proposal_id == chosen)

    base_runs = evaluate(base, dev)
    cited_failure = next(row for row in base_runs if row.run.trace_id == edit.evidence_trace_ids[0])
    timeout_failure = next(
        row
        for row in base_runs
        if not row.score.success and row.task.world and row.task.world.perturbations
    )

    # Create a minimal retry-enabled copy of the base orders harness for the timeout case.
    retry_dir = tmp_path / "orders-agent-retry"
    shutil.copytree(lab / "harnesses" / "orders-agent", retry_dir)
    actions_path = retry_dir / "policies" / "actions.yaml"
    actions_path.write_text(actions_path.read_text().replace("max_retries: 0", "max_retries: 1"))
    retry_harness = load_harness(retry_dir)

    pairs = [(cited_failure, result.winner), (timeout_failure, retry_harness)]
    synthesized = [regression_from_scored(source) for source, _ in pairs]
    suite_path = export_regression_suite(synthesized, tmp_path / "orders_regressions.jsonl")
    reg_tasks = load_regression_suite(suite_path)
    assert len(reg_tasks) == len(pairs)

    for (source, repaired_harness), reg_task in zip(pairs, reg_tasks, strict=True):
        assert source.task.world is not None and reg_task.world is not None
        assert reg_task.world.perturbations == source.task.world.perturbations

        before = execute(
            reg_task.to_input(),
            base,
            dev.fixture_dir,
            fixture_id=dev.dataset_id,
            world=reg_task.world,
            use_cache=False,
        )
        assert not score_run(reg_task, before).success

        after = execute(
            reg_task.to_input(),
            repaired_harness,
            dev.fixture_dir,
            fixture_id=dev.dataset_id,
            world=reg_task.world,
            use_cache=False,
        )
        assert score_run(reg_task, after).success
        playback = event_playback(after.run_id)
        assert playback.passed
        assert playback.live_tool_calls == 0


def test_infer_perturbations_extracts_undeclared_tool_errors_only() -> None:
    spans = [
        Span(
            trace_id="tr_1",
            span_id="sp_1",
            parent_span_id=None,
            seq=1,
            run_id="run_1",
            task_id="t1",
            harness_sha="sha",
            operation="tool",
            tool_name="refund_payment",
            error_type="timeout",
        ),
        Span(
            trace_id="tr_1",
            span_id="sp_2",
            parent_span_id=None,
            seq=2,
            run_id="run_1",
            task_id="t1",
            harness_sha="sha",
            operation="tool",
            tool_name="refund_payment",
            error_type="timeout",
        ),
        Span(
            trace_id="tr_1",
            span_id="sp_3",
            parent_span_id=None,
            seq=3,
            run_id="run_1",
            task_id="t1",
            harness_sha="sha",
            operation="tool",
            tool_name="get_order",
            error_type="timeout",
        ),
    ]
    declared = [Perturbation(tool="get_order", kind="error", error="timeout", times=1)]
    inferred = infer_perturbations(spans, existing=declared)
    assert inferred == [Perturbation(tool="refund_payment", kind="error", error="timeout", times=2)]


def test_rejects_sealed_splits_unknown_checks_vacuous_runs_and_tampered_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))

    incumbent = _write_helpdesk_harness(
        tmp_path, "hd-incumbent", require_explicit_write_request=False
    )
    repaired = _write_helpdesk_harness(tmp_path, "hd-repaired", require_explicit_write_request=True)
    sealed_task = _helpdesk_refusal_task(split="sealed")
    dataset = _helpdesk_dataset(tmp_path, [sealed_task])

    failed_run = execute(
        sealed_task.to_input(),
        incumbent,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        adapter=HelpdeskRuntimeAdapter(authorizer=None),
        world=sealed_task.world,
        use_cache=False,
    )
    sealed_scored = ScoredRun(
        task=sealed_task, run=failed_run, score=score_run(sealed_task, failed_run)
    )

    # 1. Sealed source rejected.
    with pytest.raises(RegressionError, match="sealed"):
        regression_from_scored(sealed_scored)

    # 2. Sealed target split rejected.
    with pytest.raises(RegressionError, match="sealed"):
        regression_from_run(
            failed_run.run_id,
            checks=list(sealed_task.checks),
            category="helpdesk_refusal",
            split="sealed",
        )

    # 3. Loading a JSONL suite containing a sealed task is rejected.
    bad_suite = tmp_path / "bad_sealed.jsonl"
    write_jsonl(bad_suite, [sealed_task.model_dump()])
    with pytest.raises(RegressionError, match="sealed"):
        load_regression_suite(bad_suite)

    # 4. Unknown check name is rejected by Check validation (never eval'd).
    with pytest.raises(ValidationError, match="unknown check"):
        Check(check="__import__('os').system('echo nope')", args={})

    # 5. Vacuous passing run is rejected when require_failure=True.
    dev_task = _helpdesk_refusal_task(split="dev")
    passing_run = execute(
        dev_task.to_input(),
        repaired,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        world=dev_task.world,
        use_cache=False,
    )
    assert score_run(dev_task, passing_run).success
    with pytest.raises(RegressionError, match="already passes"):
        regression_from_run(
            passing_run.run_id,
            checks=list(dev_task.checks),
            category="helpdesk_refusal",
        )

    # 6. Tampered world.json initial state fails closed.
    world_path = run_dir(failed_run.run_id) / "world.json"
    recorded_world: dict[str, Any] = json.loads(world_path.read_text())
    recorded_world["initial"]["orders"]["A10"]["status"] = "tampered"
    write_json(world_path, recorded_world)
    assert artifact_root() == tmp_path / "artifacts"
    with pytest.raises(RegressionError, match="initial state mismatch"):
        regression_from_run(
            failed_run.run_id,
            checks=list(dev_task.checks),
            category="helpdesk_refusal",
        )
