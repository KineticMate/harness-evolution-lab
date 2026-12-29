"""A failed run stays a result, unless a service failed. Nothing here calls a provider."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor

import pytest

from hel.adapters.tau_retail.agent import AgentResult, _sdk_agent_fn
from hel.cli import main
from hel.control.spend import SpendLimitReached, ledger_scope
from hel.core.adapter import ServiceFailure, get_adapter, service_call
from hel.core.harness import load_harness
from hel.core.types import Budgets, PairedReport
from hel.core.util import read_json, write_json
from hel.evaluation import report as report_module
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import evaluate, recorded_run, run_dir
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import BudgetExceeded, Tool, ToolGateway

ANSWER = {
    "content": [],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 10, "output_tokens": 1},
}


class RefusedRequest(Exception):
    def __init__(self, status_code: int, text: str = "refused") -> None:
        super().__init__(text)
        self.status_code = status_code


@pytest.fixture
def agent(lab, tmp_path, monkeypatch):
    """The model-backed search agent with its own empty run store."""
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    return load_harness(lab / "harnesses" / "search-llm-agent")


@pytest.fixture
def model(monkeypatch):
    """Install a fake model and return the list of its requests."""

    def install(reply):
        calls = []

        def fake(request):
            calls.append(request)
            return reply(len(calls))

        monkeypatch.setattr(get_adapter("search-llm"), "model_fn", fake)
        return calls

    return install


def fails(error):
    def reply(number):
        raise error

    return reply


# ---------------------------------------------------------------- the call limit


def gateway(tool, limit):
    recorder = TraceRecorder(trace_id="t", run_id="r", task_id="x", harness_sha="h")
    return ToolGateway(
        tools={"tool": Tool("tool", tool)},
        recorder=recorder,
        budgets=Budgets(max_tool_calls=limit),
    )


def test_a_failing_tool_counts_towards_the_call_limit():
    calls = []

    def broken(args):
        calls.append(args)
        raise RuntimeError("tool down")

    limited = gateway(broken, 2)
    for number in range(2):
        with pytest.raises(RuntimeError, match="tool down"):
            limited.call("tool", {"number": number})
    with pytest.raises(BudgetExceeded):
        limited.call("tool", {"number": 3})
    assert len(calls) == 2


def test_parallel_calls_cannot_pass_the_call_limit():
    running = threading.Barrier(3, timeout=5)

    def slow(args):
        running.wait()  # the first three calls overlap for certain
        return {"output": {}}

    limited = gateway(slow, 3)

    def call(number):
        try:
            limited.call("tool", {"number": number})
        except BudgetExceeded:
            return "refused"
        return "ok"

    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(call, range(12)))
    assert results.count("ok") == 3 and results.count("refused") == 9
    assert [entry.seq for entry in limited.recorded] == [1, 2, 3]


# ---------------------------------------------------------------- which failures run again


def test_an_agent_that_crashes_gets_no_second_chance(agent, dev, model, monkeypatch):
    calls = model(lambda number: ANSWER)
    adapter = get_adapter("search-llm")
    run, crashes = adapter.run, {task.id for task in dev.tasks[:10:3]}

    def crash_once(task, *args):
        output = run(task, *args)
        if task.task_id in crashes:
            crashes.remove(task.task_id)  # a second attempt would succeed
            raise KeyError("a bug in the agent")
        return output

    monkeypatch.setattr(adapter, "run", crash_once)
    first = evaluate(agent, dev, dev.tasks[:10])
    second = evaluate(agent, dev, dev.tasks[:10])
    failed = [scored.run.status == "error" for scored in first]
    assert sum(failed) == 4
    assert [scored.run.status == "error" for scored in second] == failed
    assert [scored.run.failure_cause for scored in first if scored.run.status == "error"] == [
        "agent"
    ] * 4
    assert len(calls) == 10


def test_the_runs_own_limit_is_a_result(agent, dev, model, monkeypatch):
    calls = model(lambda number: ANSWER)

    def over(*args):
        calls.append("run")
        raise BudgetExceeded("max_tool_calls=2 exceeded")

    monkeypatch.setattr(get_adapter("search-llm"), "run", over)
    for _ in range(2):
        (scored,) = evaluate(agent, dev, dev.tasks[:1])
        assert (scored.run.status, scored.run.failure_cause) == ("budget_exceeded", "agent")
    assert calls == ["run"]


def test_a_service_failure_runs_again_and_is_counted(agent, dev, model):
    def reply(number):
        if number <= 3:
            raise TimeoutError("no answer")
        return ANSWER

    calls = model(reply)
    (first,) = evaluate(agent, dev, dev.tasks[:1])  # one retry inside the evaluation
    assert (first.run.status, first.run.failure_cause, first.run.retries) == ("error", "service", 1)
    assert first.run.error == "TimeoutError: no answer"
    assert recorded_run(dev.tasks[0], agent, dev) is None
    (second,) = evaluate(agent, dev, dev.tasks[:1])
    assert (second.run.status, second.run.failure_cause, second.run.retries) == ("ok", None, 3)
    evaluate(agent, dev, dev.tasks[:1])
    assert len(calls) == 4


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (RefusedRequest(429), "service"),
        (RefusedRequest(529), "service"),
        (RefusedRequest(401), "service"),
        (RefusedRequest(400, "Your credit balance is too low"), "service"),
        (RefusedRequest(400, "You have reached your specified API usage limits."), "service"),
        (RefusedRequest(400, "prompt is too long"), "agent"),
        (RefusedRequest(413), "agent"),
    ],
)
def test_a_request_that_the_provider_rejects_is_a_failure_of_the_agent(
    agent, dev, model, error, cause
):
    calls = model(fails(error))
    (scored,) = evaluate(agent, dev, dev.tasks[:1])
    assert (scored.run.status, scored.run.failure_cause) == ("error", cause)
    assert len(calls) == (2 if cause == "service" else 1)


def test_a_service_failure_is_named_once():
    error = pytest.raises(ServiceFailure, match="^TimeoutError: slow$")
    with error, service_call(), service_call():
        raise TimeoutError("slow")


def test_a_run_refused_by_the_spend_cap_is_not_a_result(agent, dev, model):
    calls = model(lambda number: ANSWER)
    with ledger_scope(1e-9, record_refusals=True):
        (refused,) = evaluate(agent, dev, dev.tasks[:1])
    assert (refused.run.status, refused.run.failure_cause) == ("budget_exceeded", "spend_cap")
    assert calls == []
    (later,) = evaluate(agent, dev, dev.tasks[:1])
    assert later.run.status == "ok" and later.run.retries == 1


def test_an_old_failure_without_a_cause_runs_again_once(agent, dev, model, monkeypatch):
    model(lambda number: ANSWER)
    adapter = get_adapter("search-llm")
    attempts = []

    def crash(*args):
        attempts.append(1)
        raise KeyError("a bug in the agent")

    monkeypatch.setattr(adapter, "run", crash)
    (scored,) = evaluate(agent, dev, dev.tasks[:1])
    path = run_dir(scored.run.run_id) / "run.json"
    old = read_json(path)
    del old["failure_cause"], old["retries"]  # as HEL 0.2.0 wrote it
    write_json(path, old)
    for _ in range(3):
        evaluate(agent, dev, dev.tasks[:1])
    assert len(attempts) == 2


def test_a_spend_cap_inside_the_model_function_stops_the_evaluation(agent, dev, model):
    calls = model(fails(SpendLimitReached("the script has no budget left")))
    with pytest.raises(SpendLimitReached):
        evaluate(agent, dev, dev.tasks[:1])
    assert len(calls) == 1


def test_a_single_run_does_not_replace_a_sample(agent, dev, model, monkeypatch, capsys):
    calls = model(lambda number: ANSWER)
    adapter = get_adapter("search-llm")

    def crash(*args):
        raise KeyError("a bug in the agent")

    with monkeypatch.context() as broken:
        broken.setattr(adapter, "run", crash)
        (before,) = evaluate(agent, dev, dev.tasks[:1])
    command = ["run", "--task", dev.tasks[0].id, "--harness", str(agent.root)]
    assert main([*command, "--dataset", "search-v1"]) == 0
    assert before.run.run_id not in capsys.readouterr().out
    assert len(calls) == 1  # the single run is a new one
    (after,) = evaluate(agent, dev, dev.tasks[:1])
    assert after.run == before.run and after.run.failure_cause == "agent"


# ---------------------------------------------------------------- the Agent SDK


@pytest.fixture
def tau(lab, tmp_path, monkeypatch):
    """Evaluate one task with a given agent function, and return the run and the number of calls."""
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    harness = load_harness(lab / "harnesses" / "tau-retail-agent")
    dataset = load_dataset("tau-retail-v1", "dev")

    def run(agent_fn):
        calls = []

        def counted(request):
            calls.append(request)
            return agent_fn(request)

        monkeypatch.setattr(get_adapter("tau-retail-sdk"), "agent_fn", counted)
        (scored,) = evaluate(harness, dataset, dataset.tasks[:1])
        return scored.run, len(calls)

    return run


@pytest.mark.parametrize(
    ("result", "status", "cause"),
    [
        ({"subtype": "error_max_turns", "terminal_reason": "max_turns"}, "ok", None),
        ({"subtype": "error_max_budget_usd"}, "budget_exceeded", "agent"),
        ({"subtype": "success", "api_error_status": 529}, "error", "service"),
        ({"subtype": "success", "terminal_reason": "api_error"}, "error", "service"),
        ({"subtype": "error_during_execution"}, "error", "service"),
        ({"subtype": "success", "terminal_reason": "prompt_too_long"}, "error", "agent"),
        ({"subtype": "success", "api_error_status": 400}, "error", "agent"),
        (
            {"subtype": "success", "api_error_status": 400, "result": "Credit balance is too low"},
            "error",
            "service",
        ),
    ],
)
def test_the_error_result_of_claude_code_gives_the_cause(tau, monkeypatch, result, status, cause):
    """After an error result the SDK also raises, because Claude Code exits with an error code."""
    claude_agent_sdk = pytest.importorskip("claude_agent_sdk")

    async def query(**_: object) -> AsyncIterator[claude_agent_sdk.ResultMessage]:
        yield claude_agent_sdk.ResultMessage(
            duration_ms=1,
            duration_api_ms=1,
            is_error=True,
            num_turns=3,
            session_id="s",
            total_cost_usd=0.01,
            **result,
        )
        raise claude_agent_sdk.ProcessError("Command failed", exit_code=1)

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    run, calls = tau(_sdk_agent_fn())
    assert (run.status, run.failure_cause) == (status, cause)
    assert run.cost_units == 0.01
    assert calls == (2 if cause == "service" else 1)


def test_an_sdk_that_fails_without_a_result_is_a_service_failure(tau, monkeypatch):
    claude_agent_sdk = pytest.importorskip("claude_agent_sdk")

    async def query(**_: object) -> AsyncIterator[None]:
        raise claude_agent_sdk.ProcessError("Command failed", exit_code=1)
        yield

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    run, calls = tau(_sdk_agent_fn())
    assert (run.status, run.failure_cause, calls) == ("error", "service", 2)


def test_a_limit_of_the_run_counts_also_when_the_sdk_fails_after_it(tau):
    def agent_fn(request):
        for _ in range(500):
            request.call_tool("think", {"thought": "again"})
        raise RuntimeError("the session ended")

    run, calls = tau(agent_fn)
    assert (run.status, run.failure_cause, calls) == ("budget_exceeded", "agent", 1)


@pytest.mark.parametrize("stop", ["max_budget", "completed"])
def test_a_run_slightly_over_its_own_limit_is_a_result(tau, stop):
    def agent_fn(request):
        return AgentResult(reply="", cost_usd=request.max_budget_usd * 1.05, stop=stop)

    with ledger_scope(100.0, record_refusals=True) as ledger:
        run, _ = tau(agent_fn)
        assert run.failure_cause == ("agent" if stop == "max_budget" else None)
        assert ledger.report()["spent_usd"] == pytest.approx(run.cost_units)
        with pytest.raises(SpendLimitReached):  # the overrun still stops the next call
            ledger.reserve("agent.sdk", 0.01)


# ---------------------------------------------------------------- the report


@pytest.fixture
def one_sided(harness, dev):
    """Two identical harnesses. Three runs of the baseline alone failed, one from a service."""
    candidate = evaluate(harness, dev)
    baseline = list(candidate)
    solved = [n for n, scored in enumerate(baseline) if scored.score.success][:3]
    for number, cause in zip(solved, ("agent", "agent", "service"), strict=True):
        scored = baseline[number]
        baseline[number] = scored.model_copy(
            update={
                "run": scored.run.model_copy(
                    update={"status": "error", "failure_cause": cause, "retries": 2}
                ),
                "score": scored.score.model_copy(update={"success": False}),
            }
        )
    return build_report(baseline, candidate, dev)


def test_the_report_names_failed_runs_of_the_baseline(one_sided, dev):
    assert one_sided.delta_pp > 0  # the same harness twice
    assert (one_sided.baseline_hard_failures, one_sided.hard_failures) == (3, 0)
    assert (one_sided.baseline_service_failures, one_sided.service_failures) == (1, 0)
    assert (one_sided.baseline_retries, one_sided.retries) == (6, 0)
    share = 100 * 3 / len(dev.tasks)
    (warning,) = [text for text in one_sided.warnings if "baseline" in text]
    assert "3 of" in warning and f"{share:.1f} pp" in warning
    text = report_module.markdown(one_sided)
    assert "Hard failures: 0 (baseline: 3)" in text and warning in text


def test_no_warning_without_failed_baseline_runs(harness, dev):
    runs = evaluate(harness, dev)
    report = build_report(runs, runs, dev)
    assert report.baseline_hard_failures == 0
    assert not [text for text in report.warnings if "baseline" in text]


def test_a_report_from_an_older_version_still_loads(one_sided):
    old = one_sided.model_dump()
    for key in (
        "baseline_hard_failures",
        "baseline_service_failures",
        "service_failures",
        "baseline_retries",
        "retries",
    ):
        del old[key]
    loaded = PairedReport.model_validate(old)
    assert loaded.baseline_hard_failures is None
    assert "Hard failures: 0 (baseline: not recorded)" in report_module.markdown(loaded)


def test_the_client_can_name_errors_that_are_answers():
    with pytest.raises(KeyError), service_call(KeyError):
        raise KeyError("the model gave an unusable answer")
