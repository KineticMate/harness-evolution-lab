from __future__ import annotations

from pathlib import Path

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.execution import merge_results, plan_queries
from hel.adapters.search.policies import RETRIEVAL, ExecutionPolicy
from hel.core.types import Budgets, TaskInput
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway


def _run(harness, query: str):
    adapter = SearchAdapter()
    recorder = TraceRecorder(
        trace_id="trace", run_id="run", task_id="task", harness_sha=harness.sha
    )
    gateway = ToolGateway(
        tools=adapter.tools(Path(__file__).parents[1] / "datasets/search-v1"),
        recorder=recorder,
        budgets=Budgets(max_tool_calls=4),
    )
    output = adapter.run(TaskInput(task_id="task", query=query), harness, gateway, recorder)
    return output, gateway, recorder


def _execution(variant, split: str, calls: int = 2, merge: str = "round_robin"):
    return variant(
        {
            RETRIEVAL: (
                "k1: 1.2\nb: 0.75\nfield_weights:\n"
                "  title: 2.0\n  category: 1.0\n  description: 0.5\n  attributes: 1.0\n"
                "candidate_pool: 20\ntop_k: 5\nexecution:\n"
                f"  split: {split}\n  calls: {calls}\n  merge: {merge}\n"
            )
        }
    )


def test_planner_is_lossless_and_bounds_overflow():
    policy = ExecutionPolicy(split="clauses", calls=2, merge="score")
    assert plan_queries("alpha, beta and gamma; delta + epsilon", policy) == [
        "alpha beta",
        "gamma delta epsilon",
    ]
    punctuation = ExecutionPolicy(split="punctuation", calls=3, merge="score")
    assert plan_queries("alpha, and beta; gamma", punctuation) == ["alpha", "and beta", "gamma"]


def test_compound_execution_uses_real_gateway_and_exact_budget(variant):
    harness = _execution(variant, "clauses", calls=2)
    output, gateway, recorder = _run(harness, "linen and wool and cotton")
    assert gateway.calls == gateway.live_calls == 2
    assert len(output.results) == len(set(output.results)) <= 5
    plan = next(span for span in recorder.ordered() if span.operation == "execution.plan")
    assert plan.output["queries"] == ["linen", "wool cotton"]
    assert plan.output["results"] == output.results


def test_single_clause_and_legacy_keep_the_same_pipeline(harness, variant):
    configured = _execution(variant, "clauses")
    query = "linen curtain"
    legacy, legacy_gateway, legacy_recorder = _run(harness, query)
    actual, actual_gateway, actual_recorder = _run(configured, query)
    assert actual == legacy
    assert actual_gateway.calls == legacy_gateway.calls
    assert [span.operation for span in actual_recorder.ordered()] == [
        span.operation for span in legacy_recorder.ordered()
    ]


def test_merge_removes_duplicates_and_caps_visible_results():
    def rows(*ids: str):
        return [
            {"id": item_id, "score": score, "category": "category"}
            for score, item_id in enumerate(ids)
        ]

    merged = merge_results([rows("a", "b", "c"), rows("b", "d", "e")], "round_robin", 5)
    assert [item["id"] for item in merged] == [
        "a",
        "b",
        "d",
        "c",
        "e",
    ]


def test_score_sum_and_rrf_choose_different_products():
    rows = [
        [{"id": "a", "score": 18.0}, {"id": "shared", "score": 2.0}],
        [{"id": "b", "score": 12.0}, {"id": "shared", "score": 2.0}],
    ]
    assert [r["id"] for r in merge_results(rows, "score", 2)] == ["a", "b"]
    assert [r["id"] for r in merge_results(rows, "rrf", 2)] == ["shared", "a"]


def test_discovery_works_off_wands_and_requires_pool_evidence(harness, tmp_path):
    """Two overloaded term searches in an unrelated equal-score catalog."""
    import json

    from hel.core.types import Task
    from hel.evolution.execution_search import compare, diagnosis, execution_edits, shortlist
    from hel.evolution.patcher import materialize
    from hel.evolution.search_diagnosis import SearchObservation
    from scripts.p14b_actions import actions

    terms = ["tulip", "lotus", "birch", "pine"]
    items = [
        dict(id=f"{term}{i}", title=term, description="", category="plants", attributes={})
        for term in terms
        for i in range(24)
    ]
    (tmp_path / "catalog.json").write_text(json.dumps(items))
    adapter = SearchAdapter()
    tools = adapter.tools(tmp_path)
    tasks = [
        Task(
            id=f"opaque-{i}",
            family_id=f"family-{i}",
            category="neutral",
            split="dev",
            dataset_version="unit",
            query=f"{a} and {b}",
            relevant_groups=[
                [item["id"] for item in items if item["title"] == term] for term in (a, b)
            ],
            pass_threshold=1.0,
        )
        for i, (a, b) in enumerate([terms[:2], terms[2:]])
    ]

    def observe(h):
        rows = []
        for t in tasks:
            recorder = TraceRecorder(trace_id=t.id, run_id=t.id, task_id=t.id, harness_sha=h.sha)
            gateway = ToolGateway(tools=tools, recorder=recorder, budgets=h.manifest.budgets)
            result = adapter.run(TaskInput(task_id=t.id, query=t.query), h, gateway, recorder)
            pools = [[item["id"] for item in call.output["results"]] for call in gateway.recorded]
            rows.append(SearchObservation(t, pools, result.results))
        return rows

    before = observe(harness)
    evidence = diagnosis(before)
    assert evidence.missing == 2
    plans = execution_edits(harness, evidence)
    control = actions(harness, {}, set())["bm25-k1-2"]
    probes = {}
    for name, p in {**plans, "other": control}.items():
        candidate = materialize(harness, p)
        assert candidate.ok
        probes[name] = compare(before, observe(candidate.harness))
    choice = shortlist(probes, 11, width=1)[0]
    assert choice in plans and probes[choice].wins == 2
    assert probes[choice].calls == 4 and probes["other"].wins == 0

    rank_only = [
        SearchObservation(r.task, [sum(r.task.relevant_groups, [])], r.top) for r in before
    ]
    assert diagnosis(rank_only).below_cutoff == 2
    assert execution_edits(harness, diagnosis(rank_only)) == {}
