"""LLM proposer against a stand-in client. No network, no key."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hel.adapters.search.proposer import SURFACE_GUIDE
from hel.control.policy import load_gate
from hel.evolution.llm_proposer import LLMProposer, _Draft, _Drafts, _Edit
from hel.evolution.round import run_round

CONSTRAINTS = "policies/constraints.yaml"


class FakeClient:
    """Mimics ``client.beta.messages.parse``; ``reply`` builds the drafts from the prompt."""

    def __init__(self, reply, stop_reason="end_turn"):
        self.reply, self.stop_reason, self.calls = reply, stop_reason, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            stop_reason=self.stop_reason, parsed_output=self.reply(kwargs) if self.reply else None
        )


def draft(edits: dict[str, str], traces=("tr_made_up",), mechanism="m") -> _Draft:
    return _Draft(
        mechanism=mechanism,
        hypothesis="h",
        target_failure="constraint_lost",
        expected_delta_pp=10.0,
        possible_regressions=["exact_product"],
        evidence_trace_ids=list(traces),
        edits=[_Edit(path=p, content=c) for p, c in edits.items()],
    )


def run(harness, dev, selection, client):
    return run_round(
        harness, dev, selection, LLMProposer(SURFACE_GUIDE, client=client), load_gate()
    )


def test_valid_answer_goes_through_the_normal_funnel_and_can_win(harness, dev, selection):
    fixed = harness.read(CONSTRAINTS).replace(
        'negation_handling: "off"', "negation_handling: filter"
    )
    seen = {}

    def reply(kwargs):
        prompt = kwargs["messages"][0]["content"]
        seen["prompt"] = prompt
        real = prompt.split('"trace_ids": [')[1].split('"')[1]
        return _Drafts(proposals=[draft({CONSTRAINTS: fixed}, traces=(real, "tr_made_up"))])

    client = FakeClient(reply)
    result = run(harness, dev, selection, client)
    assert result.decision.decision == "WINNER"
    proposal = result.candidates[0].proposal
    assert proposal.evidence_trace_ids and "tr_made_up" not in proposal.evidence_trace_ids
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["fallbacks"] == "default"
    # the model sees DEV evidence and mutable files, never held-out data
    assert '"split": "dev"' in seen["prompt"] and "selection" not in seen["prompt"]
    assert all(f'path="{p}"' in seen["prompt"] for p in harness.manifest.allowed_mutations)
    assert "harness.yaml" not in seen["prompt"]


def test_out_of_scope_and_invalid_edits_are_rejected_by_the_gate(harness, dev, selection, lab):
    gate_before = (lab / "control" / "release_gate.yaml").read_text()
    drafts = _Drafts(
        proposals=[
            draft({"../../control/release_gate.yaml": "selection: {}\n"}, mechanism="a"),
            draft({"harness.yaml": "x: 1\n"}, mechanism="b"),
            draft({CONSTRAINTS: "negation_handling: [not, valid\n"}, mechanism="c"),
        ]
    )
    result = run(harness, dev, selection, FakeClient(lambda _: drafts))
    assert result.decision.decision == "NO_CHANGE"
    assert [v.stage for v in result.decision.verdicts] == ["static_gate"] * 3
    assert (lab / "control" / "release_gate.yaml").read_text() == gate_before


def test_refusal_or_unparseable_answer_ends_the_round_cleanly(harness, dev, selection, capsys):
    for client in (FakeClient(None), FakeClient(lambda _: _Drafts(proposals=[]), "refusal")):
        result = run(harness, dev, selection, client)
        assert result.decision.decision == "NO_CHANGE" and result.candidates == []
    assert "no usable answer" in capsys.readouterr().err


def test_proposer_counts_its_own_spend(harness, dev, selection):
    client = FakeClient(lambda _: _Drafts(proposals=[]))
    original = client._parse

    def with_usage(**kwargs):
        response = original(**kwargs)
        response.usage = SimpleNamespace(input_tokens=10_000, output_tokens=2_000)
        return response

    client.beta.messages.parse = with_usage
    proposer = LLMProposer(SURFACE_GUIDE, client=client)
    run_round(harness, dev, selection, proposer, load_gate())
    assert proposer.spent_usd == pytest.approx((10_000 * 4.0 + 2_000 * 20.0) / 1e6)


def test_opro_uses_bounded_dev_scores_and_only_edits_system_prompt(lab):
    from hel.core.harness import load_harness
    from hel.core.types import Attempt, EvidencePack
    from hel.evolution.llm_proposer import OPROProposer
    from hel.evolution.proposer import ProposerContext

    harness = load_harness(lab / "harnesses" / "search-llm-agent")
    path = "prompts/system.md"
    evidence = EvidencePack(
        harness_sha=harness.sha,
        dataset={"split": "dev"},
        baseline_metrics={},
        clusters=[],
        constraints={},
    )
    history = [
        Attempt(
            proposal_id=f"prop_{i}",
            base_harness_sha=harness.sha,
            mechanism="prompt",
            hypothesis="h",
            diff=f"--- a/{path}\n+example_{i}",
            predicted_delta_pp=0,
            dev_delta_pp=i,
            outcome="PRIVATE_RESULT",
        )
        for i in range(10)
    ]
    context = ProposerContext(
        evidence,
        harness.manifest,
        harness.sha,
        {path: "old", "policies/context.yaml": "OTHER_FILE"},
        history,
    )
    client = FakeClient(
        lambda _: _Drafts(
            proposals=[
                draft({path: "new"}),
                draft({"policies/context.yaml": "bad"}),
                draft({"harness.yaml": "bad"}),
            ]
        )
    )
    proposals = OPROProposer("guide", client=client).propose(context, 3)
    assert [p.edits for p in proposals] == [{path: "new"}]
    prompt = client.calls[0]["messages"][0]["content"]
    assert prompt.index("example_2") < prompt.index("example_9")
    assert all(x not in prompt for x in ("example_1", "PRIVATE_RESULT", "OTHER_FILE"))


def test_proposer_supports_configured_models_and_custom_prices(harness, dev, tmp_path):
    from hel.control.spend import SpendLimitReached, ledger_scope
    from hel.core.adapter import get_adapter
    from hel.evaluation.runner import evaluate
    from hel.evolution.evidence import analyze
    from hel.evolution.llm_proposer import OPROProposer
    from hel.evolution.proposer import ProposerContext

    scored = evaluate(harness, dev)
    _, evidence = analyze(harness, dev, scored, get_adapter("search"))
    context = ProposerContext(
        evidence,
        harness.manifest,
        harness.sha,
        {"prompts/system.md": "old", **harness.files},
    )

    def make_client() -> FakeClient:
        client = FakeClient(lambda _: _Drafts(proposals=[]))
        original = client._parse

        def with_usage(**kwargs):
            response = original(**kwargs)
            response.usage = SimpleNamespace(input_tokens=10_000, output_tokens=2_000)
            return response

        client.beta.messages.parse = with_usage
        return client

    sonnet_client = make_client()
    sonnet = LLMProposer(SURFACE_GUIDE, client=sonnet_client, model="claude-sonnet-5-5")
    with ledger_scope(1.0, tmp_path / "sonnet") as ledger:
        sonnet.propose(context, 1)
    expected_sonnet = (10_000 * 2.0 + 2_000 * 10.0) / 1e6
    assert sonnet.name == "llm-claude-sonnet-5-5"
    assert sonnet_client.calls[0]["model"] == "claude-sonnet-5-5"
    assert sonnet.spent_usd == pytest.approx(expected_sonnet)
    assert ledger.spent_usd == pytest.approx(expected_sonnet)

    custom_client = make_client()
    custom = OPROProposer(
        SURFACE_GUIDE,
        client=custom_client,
        model="custom-model",
        prices={"custom-model": (1.0, 5.0)},
    )
    with ledger_scope(1.0, tmp_path / "custom") as ledger:
        custom.propose(context, 1)
    expected_custom = (10_000 * 1.0 + 2_000 * 5.0) / 1e6
    assert custom.name == "opro-v1-custom-model"
    assert custom_client.calls[0]["model"] == "custom-model"
    assert custom.spent_usd == pytest.approx(expected_custom)
    assert ledger.spent_usd == pytest.approx(expected_custom)

    # An unpriced custom model fails closed under a ledger and never fabricates Opus spend.
    unpriced_client = make_client()
    unpriced = LLMProposer(SURFACE_GUIDE, client=unpriced_client, model="unpriced-model")
    with ledger_scope(1.0, tmp_path / "unpriced"), pytest.raises(SpendLimitReached, match="price"):
        unpriced.propose(context, 1)
    assert unpriced_client.calls == []
    unpriced.propose(context, 1)
    assert unpriced.spent_usd == 0.0


def test_build_proposer_and_cli_validate_proposer_model(lab):
    from hel.adapters import build_proposer
    from hel.cli import main
    from hel.evolution.llm_proposer import OPROProposer

    proposer = build_proposer("search-llm", "opro", model="claude-sonnet-5-5")
    assert isinstance(proposer, OPROProposer)
    assert proposer.model == "claude-sonnet-5-5"
    assert proposer.name == "opro-v1-claude-sonnet-5-5"

    with pytest.raises(ValueError, match="llm/opro"):
        build_proposer("search", "heuristic", model="claude-sonnet-5-5")
    with pytest.raises(ValueError, match="unknown proposer model"):
        build_proposer("search", "llm", model="not-a-priced-model")
    with pytest.raises(SystemExit, match="cannot be combined"):
        main(
            [
                "evolve",
                "--harness",
                str(lab / "harnesses/search-llm-agent"),
                "--recipe",
                "opro-v1",
                "--proposer-model",
                "claude-sonnet-5-5",
                "--budget-usd",
                "1.0",
            ]
        )
    with pytest.raises(SystemExit, match="unknown proposer model"):
        main(
            [
                "evolve",
                "--harness",
                str(lab / "harnesses/search-agent"),
                "--proposer",
                "llm",
                "--proposer-model",
                "typo-model",
            ]
        )
