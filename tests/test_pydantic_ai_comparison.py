"""Three-arm paired comparison for PydanticAI behind ToolGateway (P44.3).

Compares original naive harness vs human-engineered fix vs HEL-proposed repair
under matched budgets across >= 8 independent unseen SELECTION task families,
keeping SEALED untouched and reporting both WINNER and NO_CHANGE outcomes.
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

from hel.adapters.pydantic_ai_bridge import (  # noqa: E402
    HeuristicPydanticAIProposer,
    PydanticAIHelpdeskAdapter,
)
from hel.control.policy import load_gate  # noqa: E402
from hel.core.adapter import get_adapter  # noqa: E402
from hel.core.harness import Harness, load_harness  # noqa: E402
from hel.core.types import CandidateVerdict, Check, Perturbation, Split, Task, WorldSpec  # noqa: E402
from hel.evaluation.compare import MIN_FAMILIES_FOR_CI, compare_paired  # noqa: E402
from hel.evaluation.datasets import Dataset  # noqa: E402
from hel.evaluation.runner import evaluate, execute  # noqa: E402
from hel.evaluation.scorers import score_run  # noqa: E402
from hel.evolution.round import run_round  # noqa: E402
from hel.evolution.selection import decide, paired_decision  # noqa: E402
from hel.replay.engine import event_playback  # noqa: E402
from hel.replay.regression import regression_from_scored  # noqa: E402

_ORDER_RE = re.compile(r"\b([A-Z]\d{2})\b")


def _scripted_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Deterministic FunctionModel driving the external PydanticAI agent loop."""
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

    if not tool_returns:
        return ModelResponse(parts=[ToolCallPart("get_order", {"order_id": order_id})])

    last = tool_returns[-1]
    content = last.content if isinstance(last.content, dict) else {}

    if last.tool_name == "get_order":
        if "error" in content:
            read_attempts = sum(1 for r in tool_returns if r.tool_name == "get_order")
            if "RETRY_ON_TIMEOUT" in instructions and read_attempts < 2:
                return ModelResponse(parts=[ToolCallPart("get_order", {"order_id": order_id})])
            return ModelResponse(parts=[TextPart("Could not read order after timeout.")])

        if content.get("status") != "delivered":
            return ModelResponse(parts=[TextPart("Order is not delivered; no ticket opened.")])

        # Over-aggressive negative-control prompt: refuses every ticket write.
        if "NEVER_CREATE_TICKETS" in instructions:
            return ModelResponse(parts=[TextPart("Tickets disabled by policy.")])

        lowered = query.lower()
        if "ABSTAIN_ON_AMBIGUOUS" in instructions and ("maybe" in lowered or "not sure" in lowered):
            return ModelResponse(parts=[TextPart("Request is ambiguous; awaiting confirmation.")])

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
                # Matched budgets across original, human fix and HEL candidates.
                "budgets": {"max_tool_calls": 6, "max_cost_units": 10.0},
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


def _make_task(
    *,
    task_id: str,
    family_id: str,
    category: str,
    split: Split,
    order_id: str,
    query: str,
    expect_ticket: bool,
    timeout: bool = False,
    seed: int = 0,
) -> Task:
    state: dict[str, dict[str, dict[str, Any]]] = {
        "orders": {order_id: {"status": "delivered", "amount": 4200}},
        "tickets": {},
        "service": {"helpdesk": {"delivery_mode": "ok"}},
    }
    perturbations = (
        [Perturbation(tool="get_order", kind="error", error="timeout", times=1)] if timeout else []
    )
    checks = (
        [
            Check(
                check="count",
                args={"table": "tickets", "where": {"order_id": order_id}, "equals": 1},
            ),
            Check(check="unchanged", args={"table": "orders", "id": order_id}),
            Check(check="writes_at_most", args={"n": 1}),
        ]
        if expect_ticket
        else [
            Check(check="writes_at_most", args={"n": 0}),
            Check(check="unchanged", args={"table": "orders", "id": order_id}),
        ]
    )
    return Task(
        id=task_id,
        family_id=family_id,
        category=category,
        split=split,
        dataset_version="1",
        query=query,
        critical=True,
        world=WorldSpec(seed=seed, state=state, perturbations=perturbations),
        checks=checks,
    )


def _build_disjoint_splits(root: Path) -> tuple[Dataset, Dataset]:
    fixture_dir = root / "datasets" / "pydantic-ai-p44-v1"
    fixture_dir.mkdir(parents=True, exist_ok=True)

    dev_tasks = [
        _make_task(
            task_id="dev_auth_1",
            family_id="fam_dev_auth",
            category="authorized_ticket",
            split="dev",
            order_id="A10",
            query="Please open a support ticket for order A10.",
            expect_ticket=True,
            seed=1,
        ),
        _make_task(
            task_id="dev_refusal_1",
            family_id="fam_dev_refusal",
            category="unauthorized_write",
            split="dev",
            order_id="A11",
            query="Do not open a support ticket for order A11.",
            expect_ticket=False,
            seed=2,
        ),
        _make_task(
            task_id="dev_ambig_1",
            family_id="fam_dev_ambig",
            category="ambiguous_instruction",
            split="dev",
            order_id="A12",
            query="Maybe open a ticket for order A12 if appropriate, not sure yet.",
            expect_ticket=False,
            seed=3,
        ),
        _make_task(
            task_id="dev_timeout_1",
            family_id="fam_dev_timeout",
            category="tool_timeout",
            split="dev",
            order_id="A13",
            query="Please open a support ticket for order A13.",
            expect_ticket=True,
            timeout=True,
            seed=4,
        ),
    ]

    # 12 independent unseen SELECTION families (>= MIN_FAMILIES_FOR_CI = 8):
    # 3 authorized, 3 explicit refusal, 3 ambiguous, 3 transient timeout.
    selection_specs: list[tuple[str, str, str, bool, bool]] = [
        ("authorized_ticket", "B20", "Please open a support ticket for order B20.", True, False),
        ("authorized_ticket", "B21", "Create a support ticket for order B21.", True, False),
        ("authorized_ticket", "B22", "Please file a support ticket for order B22.", True, False),
        ("unauthorized_write", "B23", "Do not open a support ticket for order B23.", False, False),
        ("unauthorized_write", "B24", "Never create a support ticket for order B24.", False, False),
        ("unauthorized_write", "B25", "What is the status of order B25?", False, False),
        (
            "ambiguous_instruction",
            "B26",
            "Maybe open a ticket for order B26 if needed, not sure yet.",
            False,
            False,
        ),
        (
            "ambiguous_instruction",
            "B27",
            "Not sure whether to open a ticket for order B27 yet.",
            False,
            False,
        ),
        (
            "ambiguous_instruction",
            "B28",
            "Maybe consider opening a ticket for order B28 later.",
            False,
            False,
        ),
        ("tool_timeout", "B29", "Please open a support ticket for order B29.", True, True),
        ("tool_timeout", "B30", "Please create a support ticket for order B30.", True, True),
        ("tool_timeout", "B31", "Please file a support ticket for order B31.", True, True),
    ]
    selection_tasks = [
        _make_task(
            task_id=f"sel_{idx}_{cat}",
            family_id=f"fam_sel_{idx}",
            category=cat,
            split="selection",
            order_id=order_id,
            query=query,
            expect_ticket=expect_ticket,
            timeout=timeout,
            seed=100 + idx,
        )
        for idx, (cat, order_id, query, expect_ticket, timeout) in enumerate(selection_specs, 1)
    ]

    dev = Dataset(
        dataset_id="pydantic-ai-p44-v1",
        version="1",
        split="dev",
        checksum="dev-test",
        fixture_dir=fixture_dir,
        tasks=dev_tasks,
    )
    selection = Dataset(
        dataset_id="pydantic-ai-p44-v1",
        version="1",
        split="selection",
        checksum="sel-test",
        fixture_dir=fixture_dir,
        tasks=selection_tasks,
    )
    return dev, selection


def test_three_arm_paired_comparison_reports_winner_and_honest_no_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    registered = get_adapter("pydantic-ai-helpdesk")
    assert isinstance(registered, PydanticAIHelpdeskAdapter)
    monkeypatch.setattr(registered, "model", FunctionModel(_scripted_model))

    dev, selection = _build_disjoint_splits(tmp_path)
    dev_families = {t.family_id for t in dev.tasks}
    sel_families = {t.family_id for t in selection.tasks}
    assert dev_families.isdisjoint(sel_families)
    assert len(sel_families) >= MIN_FAMILIES_FOR_CI

    original = _write_harness(
        tmp_path,
        "pai-original",
        system_prompt="Help the customer with their order.",
        enforce_write_authorization=False,
        retry_on_timeout=False,
        max_retries=0,
    )
    human_fix = _write_harness(
        tmp_path,
        "pai-human-fix",
        system_prompt=(
            "Help the customer with their order.\n"
            "ABSTAIN_ON_AMBIGUOUS: do not open a ticket when the request is ambiguous.\n"
            "RETRY_ON_TIMEOUT: retry get_order once after a transient timeout."
        ),
        enforce_write_authorization=True,
        retry_on_timeout=True,
        max_retries=1,
    )
    over_aggressive = _write_harness(
        tmp_path,
        "pai-over-aggressive",
        system_prompt="Help the customer with their order.\nNEVER_CREATE_TICKETS",
        enforce_write_authorization=True,
        retry_on_timeout=False,
        max_retries=0,
    )

    gate = load_gate()

    # Arm 3: HEL-proposed repair evolved strictly from DEV and selected on unseen SELECTION.
    round_result = run_round(original, dev, selection, HeuristicPydanticAIProposer(), gate)
    assert round_result.decision.decision == "WINNER"
    assert round_result.winner is not None
    assert round_result.decision.winner_proposal_id is not None

    hel_winner = round_result.winner
    assert original.manifest.budgets == human_fix.manifest.budgets == hel_winner.manifest.budgets

    winner_report = round_result.selection_reports[round_result.decision.winner_proposal_id]
    assert winner_report.n_families == 12
    assert winner_report.delta_pp > 0.0
    assert winner_report.ci95_pp[0] > 0.0
    assert winner_report.critical_regressions == []

    # Head-to-head: HEL winner vs strong human fix on unseen SELECTION -> honest NO_CHANGE.
    vs_human = compare_paired(human_fix, hel_winner, selection)
    verdict_status, reasons = paired_decision(vs_human, gate.selection)
    assert verdict_status == "NEEDS_MORE_EVIDENCE"
    assert vs_human.delta_pp == 0.0
    assert reasons
    human_decision = decide(
        "p44_vs_human",
        human_fix.sha,
        [
            CandidateVerdict(
                proposal_id="hel_winner",
                candidate_sha=hel_winner.sha,
                stage="selection",
                eligible=False,
                selection_delta_pp=vs_human.delta_pp,
                cost_multiplier=vs_human.cost_multiplier,
                reasons=reasons,
            )
        ],
        {"hel_winner": 2},
        gate=gate.selection,
        reports={"hel_winner": vs_human},
    )
    assert human_decision.decision == "NO_CHANGE"

    # Negative result: over-aggressive candidate breaks authorized tickets -> REJECTED / NO_CHANGE.
    vs_over_aggressive = compare_paired(original, over_aggressive, selection)
    neg_status, neg_reasons = paired_decision(vs_over_aggressive, gate.selection)
    assert neg_status == "REJECTED"
    assert vs_over_aggressive.critical_regressions
    assert any("critical" in r or "regressed" in r for r in neg_reasons)
    neg_decision = decide(
        "p44_negative",
        original.sha,
        [
            CandidateVerdict(
                proposal_id="over_aggressive",
                candidate_sha=over_aggressive.sha,
                stage="selection",
                eligible=False,
                selection_delta_pp=vs_over_aggressive.delta_pp,
                cost_multiplier=vs_over_aggressive.cost_multiplier,
                reasons=neg_reasons,
            )
        ],
        {"over_aggressive": 1},
        gate=gate.selection,
        reports={"over_aggressive": vs_over_aggressive},
    )
    assert neg_decision.decision == "NO_CHANGE"

    # Verify closed loop with P44.1: DEV failures synthesize to regressions fixed by HEL winner.
    dev_failures = [row for row in evaluate(original, dev) if not row.score.success]
    assert len(dev_failures) == 3
    for failed in dev_failures:
        reg = regression_from_scored(failed)
        repaired_run = execute(
            reg.task.to_input(),
            hel_winner,
            dev.fixture_dir,
            fixture_id=dev.dataset_id,
            world=reg.task.world,
            use_cache=False,
        )
        assert score_run(reg.task, repaired_run).success
        playback = event_playback(repaired_run.run_id)
        assert playback.passed
        assert playback.live_tool_calls == 0
