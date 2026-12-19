"""LLM search agent with a scripted stand-in model. No network, no key."""

from __future__ import annotations

import json
import shutil

import pytest

from hel.control.policy import GatePolicy, SelectionGate, load_gate
from hel.core.adapter import get_adapter
from hel.core.harness import load_harness
from hel.core.types import PredictedEffect, Proposal, ScoredRun
from hel.evaluation.runner import evaluate, execute, load_spans
from hel.evaluation.scorers import score_run
from hel.evolution.patcher import materialize
from hel.evolution.round import run_round
from hel.replay import engine

USAGE = {"input_tokens": 1000, "output_tokens": 100}


def tool_use(name, payload, n=1):
    return {"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": payload}


def reply(*blocks):
    return {"content": list(blocks), "stop_reason": "tool_use", "usage": USAGE}


def scripted(request):
    """Search with the user's words, then submit: all five if told to, else one."""
    last = request["messages"][-1]["content"]
    if isinstance(last, str):
        return reply(tool_use("catalog_search", {"query": last}))
    found = json.loads(last[0]["content"])
    keep = 5 if "five" in request["system"] else 1
    return reply(tool_use("submit_results", {"ids": [r["id"] for r in found][:keep]}, 2))


@pytest.fixture()
def agent():
    adapter = get_adapter("search-llm")
    previous, adapter.model_fn = adapter.model_fn, scripted
    yield adapter
    adapter.model_fn = previous


@pytest.fixture()
def llm_harness(lab):
    return load_harness(lab / "harnesses" / "search-llm-agent")


def run(harness, dev, index=0, **kwargs):
    task = dev.tasks[index]
    return task, execute(
        task.to_input(), harness, dev.fixture_dir, fixture_id="search-v1", **kwargs
    )


def test_model_and_catalog_calls_are_traced_and_costed(agent, llm_harness, dev):
    _, record = run(llm_harness, dev, use_cache=False)
    spans = load_spans(record.run_id)
    assert [s.operation for s in spans] == ["agent.run", "model.call", "tool.call", "model.call"]
    assert [s.tool_name for s in spans[1:]] == ["model", "catalog_search", "model"]
    assert record.status == "ok" and len(record.output.results) == 1
    # two model calls at Haiku prices; the catalog is free for this agent
    assert record.cost_units == pytest.approx(2 * (1000 * 0.10 + 100 * 0.50) / 1e6)
    assert spans[1].input["args"]["system"] == llm_harness.read("prompts/system.md").strip()
    assert spans[1].input["args"]["model"] == "claude-haiku-5-5"


def test_replay_never_calls_the_model(agent, llm_harness, dev):
    _, record = run(llm_harness, dev, use_cache=False)

    def forbidden(_request):
        raise AssertionError("the model must not be called during event playback")

    agent.model_fn = forbidden
    result = engine.event_playback(record.run_id)
    assert result.passed and result.live_tool_calls == 0


def test_agent_that_never_submits_is_a_diagnosed_failure(agent, llm_harness, dev):
    agent.model_fn = lambda request: {
        "content": [{"type": "text", "text": "I think you want tape."}],
        "stop_reason": "end_turn",
        "usage": USAGE,
    }
    task, record = run(llm_harness, dev, use_cache=False)
    assert record.status == "ok" and record.output.results == []
    scored = ScoredRun(task=task, run=record, score=score_run(task, record))
    failure = agent.diagnose(scored, load_spans(record.run_id), dev.fixture_dir)
    assert failure.category == "no_submission"


def test_turn_limit_and_bad_tool_input_are_handled(agent, llm_harness, dev):
    seen = []

    def stubborn(request):
        seen.append(request["messages"][-1]["content"])
        return reply(tool_use("catalog_search", {"query": ""}, len(seen)))

    agent.model_fn = stubborn
    _, record = run(llm_harness, dev, use_cache=False)
    assert record.output.metadata == {"submitted": False, "model_turns": 3, "searches": []}
    assert seen[1][0]["is_error"] is True and "non-empty" in seen[1][0]["content"]


def test_failed_samples_are_retried_and_repeats_are_separate_samples(agent, llm_harness, dev):
    def broken(_request):
        raise ConnectionError("provider unavailable")

    agent.model_fn = broken
    _, failed = run(llm_harness, dev, 5)
    assert failed.status == "error" and "ConnectionError" in failed.error
    agent.model_fn = scripted
    _, retried = run(llm_harness, dev, 5)
    assert retried.run_id == failed.run_id and retried.status == "ok"
    _, other = run(llm_harness, dev, 5, repeat=1)
    assert other.run_id != retried.run_id


def test_parallel_evaluation_keeps_task_order(agent, llm_harness, dev):
    scored = evaluate(llm_harness, dev, dev.tasks[:20])
    assert [s.task.id for s in scored] == [t.id for t in dev.tasks[:20]]
    assert all(s.run.status == "ok" for s in scored)


def test_solver_model_is_frozen_and_schema_is_enforced(agent, llm_harness, tmp_path):
    def attempt(edits):
        proposal = Proposal(
            proposal_id="prop_x",
            base_harness_sha=llm_harness.sha,
            mechanism="m",
            hypothesis="h",
            predicted_effect=PredictedEffect(expected_delta_pp=1, target_failure="x"),
            evidence_trace_ids=[],
            edits=edits,
        )
        return " ".join(materialize(llm_harness, proposal).errors)

    assert "allowed_mutations" in attempt({"policies/model.yaml": "model: claude-opus-5-5\n"})
    assert "static validation" in attempt({"policies/context.yaml": "results_per_search: 500\n"})
    assert "static validation" in attempt({"prompts/system.md": "   \n"})
    target = tmp_path / "h"
    shutil.copytree(llm_harness.root, target)
    (target / "policies" / "model.yaml").write_text("model: some-other-model\n")
    assert "no price entry" in " ".join(agent.validate(load_harness(target)))


class PromptProposer:
    name = "prompt-edit"
    learns_from_history = False

    def propose(self, context, count):
        assert "prompts/system.md" in context.mutable_files
        assert "policies/model.yaml" not in context.mutable_files
        text = context.mutable_files["prompts/system.md"] + "\nAlways submit five products.\n"
        return [
            Proposal(
                proposal_id="prop_prompt",
                base_harness_sha=context.base_harness_sha,
                mechanism="submit-five",
                hypothesis="the agent submits too few items",
                predicted_effect=PredictedEffect(
                    expected_delta_pp=20, target_failure="selection_miss"
                ),
                evidence_trace_ids=context.evidence.clusters[0].trace_ids[:2],
                edits={"prompts/system.md": text},
            )
        ]


def test_a_prompt_edit_changes_agent_behaviour_through_the_whole_funnel(
    agent, llm_harness, dev, selection
):
    # The scripted model trades categories against each other; this test is about the
    # funnel, so use a gate that only looks at the overall effect.
    lenient = GatePolicy(
        selection=SelectionGate(
            max_category_regression_pp=100, max_critical_regressions=999, max_new_unsafe_tasks=999
        )
    )
    result = run_round(llm_harness, dev, selection, PromptProposer(), lenient)
    verdict = result.decision.verdicts[0]
    assert verdict.dev_delta_pp > 0 and verdict.selection_delta_pp > 0
    assert result.decision.decision == "WINNER"
    report = result.selection_reports["prop_prompt"]
    assert any("stochastic" in w for w in report.warnings)
    assert {c.category for c in result.evidence.clusters} <= {
        "selection_miss",
        "retrieval_miss",
        "constraint_lost",
        "no_submission",
    }


def test_agent_can_request_extra_fields_per_search_when_the_harness_allows(
    agent, llm_harness, dev, tmp_path
):
    target = tmp_path / "h"
    shutil.copytree(llm_harness.root, target)
    (target / "policies" / "context.yaml").write_text(
        "results_per_search: 5\nmax_model_turns: 3\nshow_fields: [title]\n"
        "on_request_fields: [price, stock]\n"
    )
    seen = {}

    def asks_for_price(request):
        last = request["messages"][-1]["content"]
        schema = request["tools"][0]["input_schema"]
        seen["schema"] = schema
        if isinstance(last, str):
            return reply(tool_use("catalog_search", {"query": last, "fields": ["price", "bogus"]}))
        seen["rows"] = json.loads(last[0]["content"])
        return reply(tool_use("submit_results", {"ids": [r["id"] for r in seen["rows"]]}, 2))

    agent.model_fn = asks_for_price
    task = next(t for t in dev.tasks if t.category == "exact_product")
    from hel.evaluation.datasets import load_dataset

    v2 = load_dataset("search-v2", "dev")
    execute(
        task.to_input(),
        load_harness(target),
        v2.fixture_dir,
        fixture_id="search-v2",
        use_cache=False,
    )
    assert seen["schema"]["required"] == ["query", "fields"]
    assert seen["schema"]["properties"]["fields"]["items"]["enum"] == ["price", "stock"]
    assert all(set(row) == {"id", "title", "price"} for row in seen["rows"])
    # the baseline harness exposes no such argument
    agent.model_fn = scripted
    _, record = run(llm_harness, dev, use_cache=False)
    first = load_spans(record.run_id)[1].input["args"]["tools"][0]["input_schema"]
    assert "fields" not in first["properties"]


def test_a_regression_visible_on_dev_stops_the_candidate_before_selection(
    agent, llm_harness, dev, selection
):
    result = run_round(llm_harness, dev, selection, PromptProposer(), load_gate())
    verdict = result.decision.verdicts[0]
    assert verdict.stage == "dev_smoke" and verdict.selection_delta_pp is None
    assert any("new unsafe" in reason for reason in verdict.reasons)
    example = result.attempts[0].dev_regressions[0]
    assert example["champion_behaviour"]["submitted"] is True  # contrast with the champion
    assert result.evidence.constraints["gate"]["max_cost_multiplier"] == 1.15


def test_cost_profile_reads_model_and_tool_calls_from_spans(agent, llm_harness, dev):
    from hel.evolution.round import cost_profile

    scored = evaluate(llm_harness, dev, dev.tasks[:4])
    profile = cost_profile(scored)
    # scripted agent: two model calls and one search per task, USAGE tokens per call
    assert profile["mean_model_calls_per_task"] == 2.0
    assert profile["mean_tool_calls_per_task"] == 1.0
    assert profile["mean_input_tokens_per_task"] == 2000.0
    assert profile["mean_output_tokens_per_task"] == 200.0
    assert profile["mean_cost_usd_per_task"] == pytest.approx(2 * (1000 * 0.10 + 100 * 0.50) / 1e6)


def test_evolution_stops_between_rounds_when_told_to(agent, llm_harness, dev, selection):
    from hel.evolution.round import evolve

    class Twice(PromptProposer):
        learns_from_history = True

    calls = []

    def stop():
        calls.append(1)
        return "budget nearly used"

    lenient = GatePolicy(selection=SelectionGate(min_improvement_pp=1000))
    outcome = evolve(
        llm_harness, dev, selection, Twice(), lenient, max_rounds=5, patience=5, should_stop=stop
    )
    assert len(outcome.rounds) == 1 and calls == [1]
