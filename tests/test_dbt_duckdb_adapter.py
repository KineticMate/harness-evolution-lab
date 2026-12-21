"""Offline verification tests for P47.2 30-family DuckDB+dbt suite and DbtDuckDBAdapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("duckdb")
pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from hel.adapters.dbt_duckdb_adapter import (
    MODEL_FILE,
    POLICY_FILE,
    PROMPT_FILE,
    SURFACE_GUIDE,
    DbtDuckDBAdapter,
)
from hel.adapters.dbt_duckdb_runner import DbtTask, run_dbt_candidate
from hel.adapters.dbt_duckdb_suite import extended_dbt_tasks
from hel.control.policy import load_gate
from hel.core.adapter import register
from hel.core.harness import load_harness
from hel.core.types import Task
from hel.evaluation.datasets import Dataset
from hel.evolution.llm_proposer import PydanticAIProposer
from hel.evolution.round import run_round


def test_extended_30_family_suite_splits_and_classes() -> None:
    tasks = extended_dbt_tasks()
    assert len(tasks) == 30
    dev = [t for t in tasks if t.split == "dev"]
    sel = [t for t in tasks if t.split == "selection"]
    assert len(dev) == 10
    assert len(sel) == 20
    assert len({t.family_id for t in tasks}) == 30
    assert len({t.task_id for t in tasks}) == 30
    assert len({t.model_name for t in tasks}) == 30
    classes = {t.task_class for t in tasks}
    assert classes == {
        "duplicate_join",
        "null_logic",
        "data_loss",
        "grain_dedup",
        "window_running",
        "aggregation_trap",
    }


def test_parser_error_extraction_returns_clean_duckdb_error_line() -> None:
    task = extended_dbt_tasks()[0]
    bad_alias_sql = (
        "WITH sub AS (SELECT order_id FROM main.raw_orders) "
        "SELECT o.order_id, 0.0 AS paid_total, 0 AS shipped_qty "
        "FROM main.raw_orders o LEFT JOIN sub as ON o.order_id = as.order_id"
    )
    res = run_dbt_candidate(task, bad_alias_sql)
    assert res.dbt_ok is False
    assert res.error is not None
    assert "\x1b[" not in res.error
    assert "Parser Error" in res.error or "syntax error" in res.error.lower()


def test_all_30_broken_models_fail_and_all_30_reference_models_pass() -> None:
    for task in extended_dbt_tasks():
        broken = run_dbt_candidate(task, task.broken_sql)
        assert broken.dbt_ok is True, f"{task.task_id} broken SQL failed dbt run: {broken.error}"
        assert broken.verified_output is False, f"{task.task_id} broken SQL unexpectedly passed!"
        assert broken.unaffected_preserved is True

        ref = run_dbt_candidate(task, task.reference_sql)
        assert ref.dbt_ok is True, f"{task.task_id} ref SQL failed dbt run: {ref.error}"
        assert ref.verified_output is True, f"{task.task_id} ref SQL failed verify: {ref}"
        assert ref.duplicate_joins is False
        assert ref.data_loss is False
        assert ref.unaffected_preserved is True


def _make_dataset(tasks: list[DbtTask], split: str, fixture_dir: Path) -> Dataset:
    hel_tasks = [
        Task(
            id=t.task_id,
            family_id=t.family_id,
            category=t.task_class,
            split=t.split,
            dataset_version="p47-test-v1",
            query=t.instruction,
            relevant_groups=[["VERIFIED"]],
            forbidden=["UNAFFECTED_CORRUPTED"],
        )
        for t in tasks
    ]
    return Dataset(
        dataset_id="dbt-duckdb-p47",
        version="p47-test-v1",
        split=split,  # type: ignore[arg-type]
        checksum=f"test-{split}-30",
        fixture_dir=fixture_dir,
        tasks=hel_tasks,
    )


def test_dbt_duckdb_adapter_closed_loop_evolution_offline(tmp_path: Path) -> None:
    subset = extended_dbt_tasks()[:2] + extended_dbt_tasks()[10:18]
    by_model = {t.model_name: t for t in subset}

    # Simulated executor: emits broken SQL unless the system prompt includes "PRE_AGGREGATE_RULE"
    # or a sandbox retry diagnostic is present.
    def _exec_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        chunks = [
            getattr(p, "content", "")
            for m in messages
            for p in m.parts
            if isinstance(getattr(p, "content", None), str)
        ]
        for m in messages:
            instr = getattr(m, "instructions", None)
            if isinstance(instr, str):
                chunks.append(instr)
        full = "\n".join(chunks)
        target = next(t for name, t in by_model.items() if name in full)
        if "PRE_AGGREGATE_RULE" in full or "SANDBOX_VERIFICATION_DIAGNOSTIC" in full:
            return ModelResponse(parts=[TextPart(content=target.reference_sql)])
        return ModelResponse(parts=[TextPart(content=target.broken_sql)])

    adapter = DbtDuckDBAdapter(tasks=subset, model_override=FunctionModel(_exec_fn))
    register(adapter)
    try:
        hdir = tmp_path / "harness"
        (hdir / "prompts").mkdir(parents=True)
        (hdir / "harness.yaml").write_text(
            yaml.safe_dump(
                {
                    "harness_id": "dbt-sql-baseline",
                    "version": "0.1.0",
                    "adapter": "dbt-duckdb-pydantic",
                    "scoring_profile": "ranked_retrieval_v1",
                    "allowed_mutations": [PROMPT_FILE, POLICY_FILE],
                    "budgets": {"max_tool_calls": 10, "max_cost_units": 5.0},
                }
            ),
            encoding="utf-8",
        )
        (hdir / PROMPT_FILE).write_text(
            "Repair the DuckDB dbt model and return SELECT SQL only.\n", encoding="utf-8"
        )
        (hdir / POLICY_FILE).write_text(
            yaml.safe_dump(
                {
                    "verify_before_finish": False,
                    "max_retries": 0,
                    "include_schema_ddl": True,
                    "include_parser_error": False,
                    "include_row_diagnostics": False,
                }
            ),
            encoding="utf-8",
        )
        (hdir / MODEL_FILE).write_text(
            yaml.safe_dump({"model": "openai:gpt-4o-mini"}), encoding="utf-8"
        )
        harness = load_harness(hdir)
        assert adapter.validate(harness) == []

        dev = _make_dataset(list(subset[:2]), "dev", tmp_path)
        sel = _make_dataset(list(subset[2:]), "selection", tmp_path)

        # Proposer emits a valid prompt+policy repair that turns 0/2 -> 2/2 on DEV & SELECTION.
        def _prop_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            output_tool = info.output_tools[0].name if info.output_tools else "final_result"
            payload: dict[str, Any] = {
                "proposals": [
                    {
                        "mechanism": "enable_verified_retry_and_pre_aggregate",
                        "hypothesis": (
                            "Pre-aggregating CTEs and enabling verified retry fixes fanout"
                        ),
                        "target_failure": "logic_mismatch_duplicate_join",
                        "expected_delta_pp": 50.0,
                        "possible_regressions": [],
                        "evidence_trace_ids": [],
                        "edits": [
                            {
                                "path": PROMPT_FILE,
                                "content": "PRE_AGGREGATE_RULE: pre-aggregate child tables.\n",
                            },
                            {
                                "path": POLICY_FILE,
                                "content": yaml.safe_dump(
                                    {
                                        "verify_before_finish": True,
                                        "max_retries": 1,
                                        "include_schema_ddl": True,
                                        "include_parser_error": True,
                                        "include_row_diagnostics": True,
                                    }
                                ),
                            },
                        ],
                    }
                ]
            }
            return ModelResponse(
                parts=[ToolCallPart(tool_name=output_tool, args=json.dumps(payload))]
            )

        proposer = PydanticAIProposer(SURFACE_GUIDE, model=FunctionModel(_prop_fn))
        gate = load_gate()
        gate = gate.model_copy(
            update={
                "selection": gate.selection.model_copy(
                    update={"max_p95_latency_multiplier": 4.0, "max_cost_multiplier": 4.0}
                )
            }
        )
        result = run_round(harness, dev, sel, proposer, gate, count=1)
        assert result.decision.decision == "WINNER", result.decision.verdicts
        assert result.winner is not None
        assert "PRE_AGGREGATE_RULE" in result.winner.read(PROMPT_FILE)
    finally:
        register(DbtDuckDBAdapter())
