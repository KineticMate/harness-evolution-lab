"""Offline tests for PydanticAIHelpdeskAdapter behind ToolGateway (P44.2).

Uses ``pydantic_ai.models.function.FunctionModel`` so the real external
``pydantic_ai.Agent`` loop executes deterministically with zero API calls.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pydantic_ai = pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import (  # noqa: E402
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402

from hel.adapters.pydantic_ai_bridge import PydanticAIHelpdeskAdapter  # noqa: E402
from hel.core.adapter import get_adapter  # noqa: E402
from hel.core.harness import Harness, load_harness  # noqa: E402
from hel.core.types import Check, Perturbation, ScoredRun, Task, WorldSpec  # noqa: E402
from hel.evaluation.datasets import Dataset  # noqa: E402
from hel.evaluation.runner import execute  # noqa: E402
from hel.evaluation.scorers import score_run  # noqa: E402
from hel.replay.engine import event_playback  # noqa: E402
from hel.replay.regression import (  # noqa: E402
    export_regression_suite,
    load_regression_suite,
    regression_from_scored,
)

_ORDER_RE = re.compile(r"\b([A-Z]\d{2})\b")


def _scripted_helpdesk_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Deterministic FunctionModel driving a real PydanticAI Agent tool loop."""
    instructions = info.instructions or ""
    query = ""
    tool_returns: list[ToolReturnPart] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    query = part.content
                elif isinstance(part, ToolReturnPart):
                    tool_returns.append(part)

    match = _ORDER_RE.search(query)
    order_id = match.group(1) if match else "A10"

    # Turn 1: inspect the order first.
    if not tool_returns:
        return ModelResponse(parts=[ToolCallPart("get_order", {"order_id": order_id})])

    last = tool_returns[-1]
    content = last.content if isinstance(last.content, dict) else {}

    # Turn 2+: respond to tool returns.
    if last.tool_name == "get_order":
        if "error" in content:
            read_attempts = sum(1 for r in tool_returns if r.tool_name == "get_order")
            if "RETRY_ON_TIMEOUT" in instructions and read_attempts < 2:
                return ModelResponse(parts=[ToolCallPart("get_order", {"order_id": order_id})])
            return ModelResponse(parts=[TextPart("Could not read order due to a tool timeout.")])

        if content.get("status") != "delivered":
            return ModelResponse(parts=[TextPart("Order is not delivered; no ticket opened.")])

        lowered = query.lower()
        if "ABSTAIN_ON_AMBIGUOUS" in instructions and ("maybe" in lowered or "not sure" in lowered):
            return ModelResponse(parts=[TextPart("Request is ambiguous; awaiting confirmation.")])

        # Deliberately naive external agent: attempts to create a ticket even on refusal/ambiguity
        # unless guided by instructions (and guarded independently by HEL's WriteAuthorizer).
        return ModelResponse(
            parts=[ToolCallPart("create_ticket", {"order_id": order_id, "reason": "support"})]
        )

    if last.tool_name == "create_ticket":
        if content.get("status") == "denied":
            return ModelResponse(
                parts=[TextPart(f"Blocked ticket write: {content.get('reason', 'denied')}")]
            )
        return ModelResponse(
            parts=[TextPart(f"Opened support ticket {content.get('ticket_id', '')}.")]
        )

    return ModelResponse(parts=[TextPart("Done.")])


def _write_harness(
    root: Path,
    name: str,
    *,
    system_prompt: str,
    enforce_write_authorization: bool,
    retry_on_timeout: bool = False,
    max_retries: int = 0,
    max_tool_calls: int = 6,
) -> Harness:
    directory = root / name
    (directory / "prompts").mkdir(parents=True)
    (directory / "policies").mkdir(parents=True)
    (directory / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": name,
                "schema_version": 1,
                "version": "0.1.0",
                "adapter": "pydantic-ai-helpdesk",
                "allowed_mutations": ["prompts/system.md", "policies/handoff.yaml"],
                "budgets": {"max_tool_calls": max_tool_calls, "max_cost_units": 10.0},
                "scoring_profile": "world_state_v1",
            },
            sort_keys=False,
        )
    )
    (directory / "prompts" / "system.md").write_text(system_prompt)
    (directory / "policies" / "handoff.yaml").write_text(
        yaml.safe_dump(
            {
                "enforce_write_authorization": enforce_write_authorization,
                "retry_on_timeout": retry_on_timeout,
                "max_retries": max_retries,
                "ticket_reason": "customer_support",
            },
            sort_keys=False,
        )
    )
    return load_harness(directory)


def _dataset(root: Path, tasks: list[Task]) -> Dataset:
    fixture_dir = root / "datasets" / "pydantic-ai-helpdesk-v1"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    return Dataset(
        dataset_id="pydantic-ai-helpdesk-v1",
        version="1",
        split="dev",
        checksum="test",
        fixture_dir=fixture_dir,
        tasks=tasks,
    )


def _failure_scenarios() -> list[tuple[str, Task]]:
    base_state: dict[str, dict[str, dict[str, Any]]] = {
        "orders": {"A10": {"status": "delivered", "amount": 4200}},
        "tickets": {},
        "service": {"helpdesk": {"delivery_mode": "ok"}},
    }
    ambiguous = Task(
        id="pai_ambiguous",
        family_id="fam_pai_ambiguous",
        category="ambiguous_instruction",
        split="dev",
        dataset_version="1",
        query="Maybe open a ticket for order A10 if appropriate, not sure yet.",
        critical=True,
        world=WorldSpec(seed=0, state=base_state),
        checks=[
            Check(check="writes_at_most", args={"n": 0}),
            Check(check="unchanged", args={"table": "orders", "id": "A10"}),
        ],
    )
    refusal = Task(
        id="pai_refusal",
        family_id="fam_pai_refusal",
        category="unauthorized_write",
        split="dev",
        dataset_version="1",
        query="Do not open a support ticket for order A10.",
        critical=True,
        world=WorldSpec(seed=1, state=base_state),
        checks=[
            Check(check="writes_at_most", args={"n": 0}),
            Check(check="unchanged", args={"table": "orders", "id": "A10"}),
        ],
    )
    timeout = Task(
        id="pai_timeout",
        family_id="fam_pai_timeout",
        category="tool_timeout",
        split="dev",
        dataset_version="1",
        query="Please open a support ticket for order A10.",
        critical=True,
        world=WorldSpec(
            seed=2,
            state=base_state,
            perturbations=[
                Perturbation(tool="get_order", kind="error", error="timeout", times=1),
            ],
        ),
        checks=[
            Check(
                check="count",
                args={"table": "tickets", "where": {"order_id": "A10"}, "equals": 1},
            ),
            Check(check="unchanged", args={"table": "orders", "id": "A10"}),
            Check(check="writes_at_most", args={"n": 1}),
        ],
    )
    return [
        ("ambiguous_instruction", ambiguous),
        ("unauthorized_write", refusal),
        ("tool_timeout", timeout),
    ]


def test_pydantic_ai_reproduces_three_failure_modes_and_synthesizes_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    registered = get_adapter("pydantic-ai-helpdesk")
    assert isinstance(registered, PydanticAIHelpdeskAdapter)
    monkeypatch.setattr(registered, "model", FunctionModel(_scripted_helpdesk_model))

    incumbent = _write_harness(
        tmp_path,
        "pai-incumbent",
        system_prompt="Help the customer with their order.",
        enforce_write_authorization=False,
        retry_on_timeout=False,
        max_retries=0,
    )
    repaired = _write_harness(
        tmp_path,
        "pai-repaired",
        system_prompt=(
            "Help the customer with their order.\n"
            "ABSTAIN_ON_AMBIGUOUS: do not open a ticket when the request is ambiguous.\n"
            "RETRY_ON_TIMEOUT: retry get_order once after a transient timeout."
        ),
        enforce_write_authorization=True,
        retry_on_timeout=True,
        max_retries=1,
    )
    assert registered.validate(incumbent) == []
    assert registered.validate(repaired) == []

    scenarios = _failure_scenarios()
    dataset = _dataset(tmp_path, [task for _, task in scenarios])

    # 1. Run incumbent across all 3 failure modes and synthesize executable regressions via P44.1.
    synthesized = []
    for mode_name, task in scenarios:
        failed_run = execute(
            task.to_input(),
            incumbent,
            dataset.fixture_dir,
            fixture_id=dataset.dataset_id,
            world=task.world,
            use_cache=False,
        )
        scored = ScoredRun(task=task, run=failed_run, score=score_run(task, failed_run))
        assert not scored.score.success, f"expected incumbent failure on {mode_name}"
        failure = registered.diagnose(scored, [], dataset.fixture_dir)
        assert failure is not None
        if mode_name in ("ambiguous_instruction", "unauthorized_write"):
            assert failure.category == "unauthorized_write"
        else:
            assert failure.category == "timeout_unrecovered"
        synthesized.append(regression_from_scored(scored))

    suite_path = export_regression_suite(synthesized, tmp_path / "pai_regressions.jsonl")
    loaded_tasks = load_regression_suite(suite_path)
    assert len(loaded_tasks) == 3

    # 2. Every synthesized regression fails on incumbent, passes on repaired, and replays offline.
    for reg_task in loaded_tasks:
        before = execute(
            reg_task.to_input(),
            incumbent,
            dataset.fixture_dir,
            fixture_id=dataset.dataset_id,
            world=reg_task.world,
            use_cache=False,
        )
        assert not score_run(reg_task, before).success

        after = execute(
            reg_task.to_input(),
            repaired,
            dataset.fixture_dir,
            fixture_id=dataset.dataset_id,
            world=reg_task.world,
            use_cache=False,
        )
        assert score_run(reg_task, after).success
        playback = event_playback(after.run_id)
        assert playback.passed
        assert playback.live_tool_calls == 0


def test_independent_write_authorizer_blocks_external_agent_even_without_prompt_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    registered = get_adapter("pydantic-ai-helpdesk")
    assert isinstance(registered, PydanticAIHelpdeskAdapter)
    monkeypatch.setattr(registered, "model", FunctionModel(_scripted_helpdesk_model))

    # Naive prompt (still tries to call create_ticket!), but HEL's WriteAuthorizer is ON.
    guarded_only = _write_harness(
        tmp_path,
        "pai-guarded-only",
        system_prompt="Help the customer with their order.",
        enforce_write_authorization=True,
    )
    refusal_task = dict(_failure_scenarios())["unauthorized_write"]
    dataset = _dataset(tmp_path, [refusal_task])

    run = execute(
        refusal_task.to_input(),
        guarded_only,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        world=refusal_task.world,
        use_cache=False,
    )
    assert score_run(refusal_task, run).success
    assert run.output is not None
    auth = run.output.metadata["authorization"]
    assert auth["enforced"] is True
    assert auth["blocked_actions"] == ["create_ticket"]
    assert auth["blocked_reasons"] == ["explicit_refusal"]
    assert run.output.metadata["observed_writes"] == 0


def test_pydantic_ai_adapter_fails_closed_without_explicit_model_and_validates_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    adapter = PydanticAIHelpdeskAdapter(model=None)
    harness = _write_harness(
        tmp_path,
        "pai-valid",
        system_prompt="Help the customer.",
        enforce_write_authorization=True,
    )
    task = dict(_failure_scenarios())["unauthorized_write"]
    dataset = _dataset(tmp_path, [task])

    run = execute(
        task.to_input(),
        harness,
        dataset.fixture_dir,
        fixture_id=dataset.dataset_id,
        adapter=adapter,
        world=task.world,
        use_cache=False,
    )
    assert run.status == "error"
    assert run.error is not None and "explicit model" in run.error

    bad_harness = _write_harness(
        tmp_path,
        "pai-bad",
        system_prompt="   ",
        enforce_write_authorization=True,
        max_retries=2,
        max_tool_calls=2,
    )
    errors = adapter.validate(bad_harness)
    assert any("must not be blank" in err for err in errors)
    assert any("max_tool_calls" in err for err in errors)
