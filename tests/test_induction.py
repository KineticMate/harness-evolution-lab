"""Offline checks for induced, declarative constraint-span rules."""

from __future__ import annotations

from collections.abc import Callable

from hel.adapters.search.agent import SearchAdapter, apply_rule
from hel.adapters.search.policies import CONSTRAINTS, SpanRule
from hel.core.harness import Harness
from hel.core.types import AgentOutput, RunRecord, Score, ScoredRun, Span, Task
from hel.evolution.capability_gap import diagnose
from hel.evolution.induction import propose_rules


def _parent(harness: Harness, variant: Callable[[dict[str, str]], Harness]) -> Harness:
    """The deployed G0 has filtering enabled; keep the test parent explicit."""
    constraints = harness.read(CONSTRAINTS).replace(
        'negation_handling: "off"', 'negation_handling: "filter"'
    )
    return variant({CONSTRAINTS: constraints})


def _row(
    parent: Harness,
    task_id: str,
    family_id: str,
    query: str,
    *,
    success: bool,
    forbidden: int,
    has_forbidden: bool = True,
) -> ScoredRun:
    task = Task(
        id=task_id,
        family_id=family_id,
        category="synthetic",
        split="dev",
        dataset_version="synthetic",
        query=query,
        relevant_groups=[["wanted"]],
        forbidden=["blocked"] if has_forbidden else [],
    )
    run = RunRecord(
        run_id=f"run-{task_id}",
        trace_id=f"trace-{task_id}",
        task_id=task_id,
        harness_sha=parent.sha,
        fixture_sha="synthetic-fixture",
        # Local catalog lookups are recorded as live tool calls even in offline mode.
        mode="offline",
        status="ok",
        output=AgentOutput(results=["wanted", "blocked"]),
        tool_calls=1,
        live_tool_calls=1,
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


def _trace(row: ScoredRun) -> list[Span]:
    common = {
        "trace_id": row.run.trace_id,
        "run_id": row.run.run_id,
        "task_id": row.task.id,
        "harness_sha": row.run.harness_sha,
        "parent_span_id": None,
    }
    return [
        Span(
            span_id=f"extract-{row.task.id}",
            seq=1,
            operation="constraint.extract",
            output={"excluded": []},
            **common,
        ),
        Span(
            span_id=f"filter-{row.task.id}",
            seq=2,
            operation="constraint.filter",
            output={"removed": 0},
            **common,
        ),
    ]


def _persistent_diagnosis(rows: list[ScoredRun]) -> dict[str, object]:
    return diagnose(rows, {row.task.id: _trace(row) for row in rows}, {"measured-edit": rows})


def test_induces_unseen_boundary_and_emits_valid_harness_proposals(harness, variant):
    parent = _parent(harness, variant)
    rows = [
        _row(
            parent,
            "synthetic-a",
            "family-a",
            "cobalt lantern amidst meridian dross",
            success=False,
            forbidden=1,
        ),
        _row(
            parent,
            "synthetic-b",
            "family-b",
            "amber buoy amidst meridian slag",
            success=False,
            forbidden=1,
        ),
    ]

    diagnosis = _persistent_diagnosis(rows)
    assert diagnosis["target"] == "constraints"
    # This reproduces the real local offline recording shape, rather than treating
    # a local catalog lookup as provider evidence.
    assert all(row.run.mode == "offline" and row.run.live_tool_calls == 1 for row in rows)

    markers, proposals = propose_rules(parent, rows, diagnosis, product_words=set())

    assert markers == {"amidst meridian": 2}
    assert len(proposals) == 16
    candidate = variant(proposals[0].edits)
    assert SearchAdapter().validate(candidate) == []
    rule = SpanRule.model_validate(candidate.yaml(CONSTRAINTS)["span_rule"])
    assert apply_rule("cobalt lantern amidst meridian dross", rule) == (
        "cobalt lantern",
        ["dross"],
    )


def test_refuses_to_learn_marker_seen_in_clean_control(harness, variant):
    parent = _parent(harness, variant)
    rows = [
        _row(
            parent,
            "synthetic-a",
            "family-a",
            "cobalt lantern amidst meridian dross",
            success=False,
            forbidden=1,
        ),
        _row(
            parent,
            "synthetic-b",
            "family-b",
            "amber buoy amidst meridian slag",
            success=False,
            forbidden=1,
        ),
        _row(
            parent,
            "clean-control",
            "family-clean",
            "silver chair amidst meridian rope",
            success=True,
            forbidden=0,
            has_forbidden=False,
        ),
    ]

    diagnosis = _persistent_diagnosis(rows)
    assert diagnosis["target"] == "constraints"
    markers, proposals = propose_rules(parent, rows, diagnosis, product_words=set())

    assert markers == {}
    assert proposals == []


def test_rule_guard_refuses_ambiguous_clauses_and_preserves_legacy_fallback():
    rule = SpanRule(markers=["amidst meridian"], phase="query", width=2, protect_shared=True)

    assert apply_rule("cobalt lantern simply dross", rule) is None
    assert apply_rule("cobalt lantern amidst meridian dross, gravel", rule) is None
    assert apply_rule("amidst meridian dross", rule) is None
