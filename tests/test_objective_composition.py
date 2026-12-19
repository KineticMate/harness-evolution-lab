"""Focused coverage for the optional DEV-only composition recipe."""

from __future__ import annotations

from hel.adapters.orders.proposer import ACTIONS, INTENTS, HeuristicOrdersProposer
from hel.core.harness import load_harness
from hel.core.types import Attempt, EvidencePack, FailureCluster, PredictedEffect, Proposal
from hel.evolution.composition import CompositionPlan, compose_proposals
from hel.evolution.proposer import ProposerContext


def _context(
    harness, *, history: list[Attempt] | None = None, max_changed_files: int | None = None
) -> ProposerContext:
    evidence = EvidencePack(
        harness_sha=harness.sha,
        dataset={"split": "dev"},
        baseline_metrics={"success": 0.5},
        constraints={},
        clusters=[],
    )
    return ProposerContext(
        evidence=evidence,
        manifest=(
            harness.manifest
            if max_changed_files is None
            else harness.manifest.model_copy(update={"max_changed_files": max_changed_files})
        ),
        base_harness_sha=harness.sha,
        mutable_files={path: harness.read(path) for path in harness.manifest.allowed_mutations},
        history=history or [],
    )


def _proposal(
    context: ProposerContext, pid: str, mechanism: str, path: str, delta: float
) -> Proposal:
    return Proposal(
        proposal_id=pid,
        base_harness_sha=context.base_harness_sha,
        mechanism=mechanism,
        hypothesis=f"Improve {mechanism}",
        predicted_effect=PredictedEffect(expected_delta_pp=delta, target_failure=mechanism),
        evidence_trace_ids=[f"trace-{pid}"],
        edits={path: context.mutable_files[path] + f"\n# {pid}\n"},
    )


def _attempt(
    context: ProposerContext,
    mechanism: str,
    delta: float,
    *,
    objective_gain: float | None = None,
    regression: bool = False,
) -> Attempt:
    return Attempt(
        proposal_id=f"prior-{mechanism}",
        base_harness_sha=context.base_harness_sha,
        mechanism=mechanism,
        hypothesis="historical DEV attempt",
        diff="",
        predicted_delta_pp=1.0,
        outcome="NO_CHANGE",
        dev_delta_pp=delta,
        dev_objective_gain=objective_gain,
        dev_regressions=[{"category": "unsafe_write"}] if regression else [],
    )


def test_disabled_mode_is_a_strict_budgeted_passthrough(lab):
    harness = load_harness(lab / "harnesses" / "orders-agent")
    context = _context(harness)
    proposals = [
        _proposal(context, "a", "action", ACTIONS, 2),
        _proposal(context, "b", "intent", INTENTS, 1),
    ]

    assert compose_proposals(context, proposals, 1) == [proposals[0]]


def test_pairwise_composes_disjoint_edits_with_deterministic_id_and_budget(lab):
    harness = load_harness(lab / "harnesses" / "orders-agent")
    context = _context(
        harness,
        # Quality delta can be negative in a cost-oriented recipe. The explicit
        # paired-DEV objective, not a hidden quality preference, keeps it usable.
        history=[_attempt(_context(harness), "action", -3, objective_gain=2)],
        max_changed_files=2,
    )
    proposals = [
        _proposal(context, "a", "action", ACTIONS, 2),
        _proposal(context, "b", "intent", INTENTS, 2),
        _proposal(context, "c", "third", ACTIONS, 1),
    ]
    plan = CompositionPlan(mode="pairwise-dev-v1", max_pairs=8)

    first = compose_proposals(context, proposals, 3, plan=plan)
    second = compose_proposals(context, list(reversed(proposals)), 3, plan=plan)

    assert len(first) == 3
    assert len([item for item in first if not item.mechanism.startswith("composition/")]) >= 2
    composites = [item for item in first if item.mechanism.startswith("composition/")]
    assert len(composites) == 1
    assert set(composites[0].edits) == {ACTIONS, INTENTS}
    assert [item.proposal_id for item in first] == [item.proposal_id for item in second]


def test_pairwise_never_combines_overlapping_files_or_known_bad_mechanisms(lab):
    harness = load_harness(lab / "harnesses" / "orders-agent")
    seed = _context(harness)
    context = _context(
        harness,
        history=[_attempt(seed, "bad", -1), _attempt(seed, "regressed", 2, regression=True)],
    )
    proposals = [
        _proposal(context, "a", "bad", ACTIONS, 9),
        _proposal(context, "b", "good", INTENTS, 8),
        _proposal(context, "c", "regressed", INTENTS, 7),
    ]

    result = compose_proposals(context, proposals, 5, plan=CompositionPlan(mode="pairwise-dev-v1"))

    assert not any(item.mechanism.startswith("composition/") for item in result)
    assert {item.proposal_id for item in proposals}.issubset({item.proposal_id for item in result})


def test_neutral_paired_dev_memory_does_not_block_a_new_pair(lab):
    harness = load_harness(lab / "harnesses" / "orders-agent")
    seed = _context(harness)
    context = _context(
        harness,
        history=[_attempt(seed, "neutral", 0, objective_gain=0)],
        max_changed_files=2,
    )
    proposals = [
        _proposal(context, "a", "neutral", ACTIONS, 2),
        _proposal(context, "b", "other", INTENTS, 2),
    ]

    result = compose_proposals(context, proposals, 2, plan=CompositionPlan(mode="pairwise-dev-v1"))

    assert any(item.mechanism.startswith("composition/") for item in result)


def test_orders_adapter_proposals_can_be_composed_before_materialisation(lab):
    """Concrete v0.1.1 adapter example: no evaluator, selection, or model call."""

    harness = load_harness(lab / "harnesses" / "orders-agent")
    evidence = EvidencePack(
        harness_sha=harness.sha,
        dataset={"split": "dev"},
        baseline_metrics={"success": 0.5},
        constraints={},
        clusters=[
            FailureCluster(
                cluster_id="retry",
                category="tool_error_unhandled",
                count=3,
                sample_size=10,
                severity="high",
                trace_ids=["retry-trace"],
                observed_pattern="timeout",
                linked_artifacts=[],
                examples=[],
            ),
            FailureCluster(
                cluster_id="intent",
                category="intent_miss",
                count=3,
                sample_size=10,
                severity="medium",
                trace_ids=["intent-trace"],
                observed_pattern="miss",
                linked_artifacts=[],
                examples=[
                    {"expected_intent": "refund", "query": "please reimburse my purchase"},
                    {"expected_intent": "refund", "query": "can you reimburse this item"},
                ],
            ),
        ],
    )
    context = ProposerContext(
        evidence=evidence,
        manifest=harness.manifest,
        base_harness_sha=harness.sha,
        mutable_files={path: harness.read(path) for path in harness.manifest.allowed_mutations},
    )

    source = HeuristicOrdersProposer().propose(context, 4)
    result = compose_proposals(context, source, 3, plan=CompositionPlan(mode="pairwise-dev-v1"))

    assert {item.proposal_id for item in result} & {item.proposal_id for item in source}
    assert all(item.base_harness_sha == harness.sha for item in result)
    assert all(set(item.edits).issubset(harness.manifest.allowed_mutations) for item in result)
