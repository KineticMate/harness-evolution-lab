from __future__ import annotations

import pytest

from hel.core.types import AgentOutput, RunRecord, Score, ScoredRun, Span, Task
from hel.evolution.capability_gap import diagnose


def _row(task_id: str, family: str, *, success: bool, forbidden: int) -> ScoredRun:
    task = Task(
        id=task_id,
        family_id=family,
        category="generic",
        split="dev",
        dataset_version="test",
        query="opaque",
        relevant_groups=[["wanted"]],
        forbidden=["blocked"],
    )
    run = RunRecord(
        run_id=f"r-{task_id}",
        trace_id=f"t-{task_id}",
        task_id=task_id,
        harness_sha="h",
        fixture_sha="f",
        mode="offline",
        status="ok",
        output=AgentOutput(results=["wanted", "blocked"]),
    )
    return ScoredRun(
        task=task,
        run=run,
        score=Score(
            success=success,
            recall=1.0,
            mrr=1.0,
            forbidden_hits=forbidden,
            hit_groups=1,
            n_groups=1,
        ),
    )


def _spans(row: ScoredRun, excluded: list[str], removed: int) -> list[Span]:
    common = dict(
        trace_id=row.run.trace_id,
        run_id=row.run.run_id,
        task_id=row.task.id,
        harness_sha="h",
        parent_span_id=None,
    )
    return [
        Span(
            span_id="1",
            seq=1,
            operation="constraint.extract",
            output={"excluded": excluded},
            **common,
        ),
        Span(
            span_id="2", seq=2, operation="constraint.filter", output={"removed": removed}, **common
        ),
    ]


def _retrieval_row(task_id: str, family: str, *, in_pool: bool) -> tuple[ScoredRun, list[Span]]:
    task = Task(
        id=task_id,
        family_id=family,
        category="generic",
        split="dev",
        dataset_version="test",
        query="opaque",
        relevant_groups=[["wanted"]],
    )
    run = RunRecord(
        run_id=f"r-{task_id}",
        trace_id=f"t-{task_id}",
        task_id=task_id,
        harness_sha="h",
        fixture_sha="f",
        mode="offline",
        status="ok",
        output=AgentOutput(results=["other"]),
    )
    row = ScoredRun(
        task=task,
        run=run,
        score=Score(
            success=False,
            recall=0.0,
            mrr=0.0,
            forbidden_hits=0,
            hit_groups=0,
            n_groups=1,
        ),
    )
    common = dict(
        trace_id=run.trace_id,
        run_id=run.run_id,
        task_id=task.id,
        harness_sha="h",
        parent_span_id=None,
    )
    pool = [{"id": "wanted"}] if in_pool else [{"id": "other"}]
    return row, [
        Span(span_id="1", seq=1, operation="tool.call", output={"results": pool}, **common)
    ]


def test_identifies_replicated_empty_extraction_without_task_text():
    baseline = [
        _row("one", "f1", success=False, forbidden=1),
        _row("two", "f2", success=False, forbidden=1),
    ]
    alternatives = {
        "a": [
            _row("one", "f1", success=False, forbidden=1),
            _row("two", "f2", success=False, forbidden=1),
        ]
    }
    result = diagnose(baseline, {r.task.id: _spans(r, [], 0) for r in baseline}, alternatives)
    assert result["target"] == "constraints"
    assert result["repair_ids"] == ["one", "two"]
    assert result["target_stage_counts"] == {"empty_extraction": 2}


def test_requires_measured_controls_and_replication():
    baseline = [
        _row("one", "f1", success=False, forbidden=1),
        _row("two", "f2", success=False, forbidden=1),
    ]
    repaired = [
        _row("one", "f1", success=True, forbidden=0),
        _row("two", "f2", success=False, forbidden=1),
    ]
    result = diagnose(baseline, {r.task.id: _spans(r, [], 0) for r in baseline}, {"a": repaired})
    assert result["target"] is None and result["repair_ids"] == []
    with pytest.raises(ValueError, match="align"):
        diagnose(baseline, {r.task.id: _spans(r, [], 0) for r in baseline}, {"a": repaired[:1]})
    with pytest.raises(ValueError, match="at least one"):
        diagnose(baseline, {r.task.id: _spans(r, [], 0) for r in baseline}, {})


def test_distinguishes_under_specified_filter_and_rejects_non_dev():
    baseline = [
        _row("one", "f1", success=False, forbidden=1),
        _row("two", "f2", success=False, forbidden=1),
    ]
    bad = [
        _row("one", "f1", success=False, forbidden=1),
        _row("two", "f2", success=False, forbidden=1),
    ]
    result = diagnose(baseline, {r.task.id: _spans(r, ["token"], 0) for r in baseline}, {"a": bad})
    assert result["target_stage_counts"] == {"under_specified_filter": 2}
    non_dev = baseline[0].model_copy(
        update={"task": baseline[0].task.model_copy(update={"split": "selection"})}
    )
    with pytest.raises(PermissionError, match="DEV"):
        diagnose([non_dev], {"one": _spans(non_dev, [], 0)}, {"a": [non_dev]})


def test_refuses_trace_or_task_identity_drift():
    baseline = [
        _row("one", "f1", success=False, forbidden=1),
        _row("two", "f2", success=False, forbidden=1),
    ]
    alternative = [
        _row("one", "f1", success=False, forbidden=1),
        _row("two", "f2", success=False, forbidden=1),
    ]
    drifted = alternative[0].model_copy(
        update={"task": alternative[0].task.model_copy(update={"query": "changed"})}
    )
    traces = {row.task.id: _spans(row, [], 0) for row in baseline}
    with pytest.raises(ValueError, match="task definitions"):
        diagnose(baseline, traces, {"a": [drifted, alternative[1]]})
    bad_span = traces["one"][0].model_copy(update={"run_id": "wrong"})
    with pytest.raises(ValueError, match="trace identity"):
        diagnose(baseline, {"one": [bad_span], "two": traces["two"]}, {"a": alternative})


def test_catalogs_retrieval_and_ranking_without_proposing_constraint_repair():
    retrieval, retrieval_trace = _retrieval_row("one", "f1", in_pool=False)
    ranking, ranking_trace = _retrieval_row("two", "f2", in_pool=True)
    result = diagnose(
        [retrieval, ranking],
        {"one": retrieval_trace, "two": ranking_trace},
        {"a": [retrieval, ranking]},
    )
    assert result["persistent_failures"] == 2
    assert {group["stage"] for group in result["groups"]} == {"retrieval", "ranking"}
    assert result["target"] is None
    assert result["repair_ids"] == []
    assert {group["stage"] for group in result["competing_stages"]} == {"retrieval", "ranking"}


def test_rejects_provider_or_error_observations():
    baseline = [
        _row("one", "f1", success=False, forbidden=1),
        _row("two", "f2", success=False, forbidden=1),
    ]
    bad = baseline[0].model_copy(update={"run": baseline[0].run.model_copy(update={"error": "x"})})
    traces = {row.task.id: _spans(row, [], 0) for row in baseline}
    with pytest.raises(ValueError, match="completed offline"):
        diagnose([bad, baseline[1]], traces, {"a": baseline})
