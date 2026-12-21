"""Offline verification tests for P39 DuckDB + dbt transformation-repair runner."""

from __future__ import annotations

import pytest

pytest.importorskip("duckdb")

from hel.adapters.dbt_duckdb_runner import (
    _sanitized_env,
    describe_raw_schema,
    frozen_tasks,
    run_dbt_candidate,
)


def test_frozen_tasks_have_disjoint_splits_and_unique_families() -> None:
    tasks = frozen_tasks()
    assert len(tasks) == 12
    dev = [t for t in tasks if t.split == "dev"]
    sel = [t for t in tasks if t.split == "selection"]
    assert len(dev) == 4
    assert len(sel) == 8
    assert len({t.family_id for t in tasks}) == 12
    assert len({t.task_id for t in tasks}) == 12


def test_sanitized_env_strips_provider_and_cloud_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("GH_TOKEN", "ghp_secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    env = _sanitized_env()
    assert "OPENAI_API_KEY" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert "GH_TOKEN" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["DBT_SEND_ANONYMOUS_USAGE_STATS"] == "false"


def test_all_12_broken_models_fail_and_all_12_reference_models_pass() -> None:
    tasks = frozen_tasks()
    for task in tasks:
        schema = describe_raw_schema(task)
        assert "main." in schema
        broken_res = run_dbt_candidate(task, task.broken_sql)
        assert broken_res.dbt_ok is True, (
            f"{task.task_id} broken SQL failed dbt run: {broken_res.error}"
        )
        assert broken_res.verified_output is False, (
            f"{task.task_id} broken SQL unexpectedly passed!"
        )
        assert broken_res.unaffected_preserved is True

        ref_res = run_dbt_candidate(task, task.reference_sql)
        assert ref_res.dbt_ok is True, (
            f"{task.task_id} reference SQL failed dbt run: {ref_res.error}"
        )
        assert ref_res.verified_output is True, (
            f"{task.task_id} reference SQL failed verify: {ref_res}"
        )
        assert ref_res.duplicate_joins is False
        assert ref_res.data_loss is False
        assert ref_res.unaffected_preserved is True


def test_syntax_error_candidate_reports_dbt_failure_cleanly() -> None:
    task = frozen_tasks()[0]
    res = run_dbt_candidate(task, "SELECT FROM INVALID SQL SYNTAX %%%")
    assert res.dbt_ok is False
    assert res.verified_output is False
    assert res.error is not None
