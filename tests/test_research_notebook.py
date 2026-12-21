"""Offline unit tests for P50 DEV-only evolving ResearchNotebook (NavSkill-inspired)."""

from __future__ import annotations

import pytest

from hel.control.policy import load_gate
from hel.core.harness import Harness
from hel.core.types import Attempt, PredictedEffect, Proposal
from hel.evaluation.datasets import Dataset
from hel.evolution.llm_proposer import PydanticAIProposer
from hel.evolution.notebook import ResearchNotebook, _sanitize_attempt_dev_only
from hel.evolution.proposer import ProposerContext
from hel.evolution.round import evolve
from hel.evolution.screening import Screening

CONSTRAINTS = "policies/constraints.yaml"


def _make_proposal(harness: Harness, pid: str, text: str) -> Proposal:
    return Proposal(
        proposal_id=pid,
        base_harness_sha=harness.sha,
        mechanism=f"mech_{pid}",
        hypothesis=f"hyp_{pid}",
        predicted_effect=PredictedEffect(
            expected_delta_pp=10.0, target_failure="constraint_lost", possible_regressions=[]
        ),
        evidence_trace_ids=[],
        edits={CONSTRAINTS: text},
    )


def test_notebook_sanitization_strips_selection_outcomes(harness: Harness) -> None:
    attempt = Attempt(
        proposal_id="prop_1",
        base_harness_sha=harness.sha,
        mechanism="test_mech",
        hypothesis="test_hyp",
        diff="--- a/x\n+++ b/x\n",
        predicted_delta_pp=5.0,
        outcome="rejected at selection: selection_delta_pp=-2.0 secret_selection_info",
        dev_delta_pp=8.0,
    )
    sanitized = _sanitize_attempt_dev_only(attempt)
    assert "selection" not in str(sanitized).lower()
    assert sanitized["dev_outcome"] == "DEV delta +8.00 pp"

    mb_attempt = attempt.model_copy(
        update={
            "outcome": "screened out on 6-task DEV minibatch (net_wins=0)",
            "dev_delta_pp": None,
        }
    )
    mb_sanitized = _sanitize_attempt_dev_only(mb_attempt)
    assert "DEV minibatch" in mb_sanitized["dev_outcome"]


def test_notebook_updates_across_rounds_and_injects_into_proposer_prompt(
    harness: Harness, dev: Dataset, selection: Dataset
) -> None:
    unchanged_text = harness.read(CONSTRAINTS)
    seen_notebooks: list[str] = []
    seen_prompts: list[str] = []

    class _TrackingProposer:
        name = "test-nb-proposer"
        learns_from_history = True

        def __init__(self) -> None:
            self.call = 0

        def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
            self.call += 1
            seen_notebooks.append(context.notebook)
            # Also verify LLMProposer._prompt renders <research_notebook> when non-empty.
            prompt = PydanticAIProposer("guide")._prompt(context, count)
            seen_prompts.append(prompt)
            return [
                _make_proposal(
                    harness,
                    f"prop_nb_{self.call}",
                    f"# nb {self.call}\n" + unchanged_text,
                )
            ]

    updater_inputs: list[str] = []

    def _fake_updater(prompt: str) -> str:
        updater_inputs.append(prompt)
        return f"## Current Bottleneck\nRound {len(updater_inputs)} synthesis."

    nb = ResearchNotebook(updater=_fake_updater, max_chars=2000)
    evo = evolve(
        harness,
        dev,
        selection,
        _TrackingProposer(),
        load_gate(),
        max_rounds=2,
        count=1,
        patience=2,
        screening=Screening(strategy="minibatch", keep=1, minibatch_size=4, seed=5),
        notebook=nb,
    )
    assert len(evo.rounds) == 2
    assert nb.call_count == 2
    # Round 1 saw empty notebook; Round 2 saw Round 1's synthesized notebook.
    assert seen_notebooks[0] == ""
    assert "Round 1 synthesis." in seen_notebooks[1]
    assert "<research_notebook>" not in seen_prompts[0]
    assert "<research_notebook>" in seen_prompts[1]
    # Persisted on disk and free of selection leakage.
    assert (evo.directory / "notebook.md").is_file()
    assert "Round 2 synthesis." in (evo.directory / "notebook.md").read_text(encoding="utf-8")
    assert all("selection_delta" not in inp for inp in updater_inputs)


def test_notebook_works_with_pydantic_ai_function_model_offline(
    harness: Harness, dev: Dataset, selection: Dataset
) -> None:
    pytest.importorskip("pydantic_ai")
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    def _model_fn(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("## Current Bottleneck\nOffline FunctionModel note.")])

    nb = ResearchNotebook(model=FunctionModel(_model_fn), max_chars=1000)
    unchanged_text = harness.read(CONSTRAINTS)

    class _OneShotProposer:
        name = "test-oneshot"
        learns_from_history = False

        def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
            return [_make_proposal(harness, "prop_x", "# x\n" + unchanged_text)]

    evo = evolve(
        harness,
        dev,
        selection,
        _OneShotProposer(),
        load_gate(),
        max_rounds=1,
        count=1,
        notebook=nb,
    )
    assert nb.call_count == 1
    assert "Offline FunctionModel note." in (evo.directory / "notebook.md").read_text(
        encoding="utf-8"
    )


def test_notebook_validates_max_chars() -> None:
    with pytest.raises(ValueError, match="max_chars"):
        ResearchNotebook(max_chars=100)
