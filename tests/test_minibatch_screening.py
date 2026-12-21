"""Offline tests for P49 minibatch screening on stochastic and deterministic adapters."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hel.control.policy import load_gate
from hel.core.harness import Harness
from hel.core.types import PredictedEffect, Proposal
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate
from hel.evolution.patcher import materialize
from hel.evolution.proposer import ProposerContext
from hel.evolution.round import _search_settings, evolve, run_round
from hel.evolution.screening import Screening, screen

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


def test_minibatch_screening_drops_non_improving_and_keeps_top_survivors(
    harness: Harness, dev: Dataset
) -> None:
    baseline = evaluate(harness, dev)
    fixed_text = harness.read(CONSTRAINTS).replace(
        'negation_handling: "off"', "negation_handling: filter"
    )
    unchanged_text = harness.read(CONSTRAINTS)
    c_good = materialize(harness, _make_proposal(harness, "prop_good", fixed_text))
    c_flat = materialize(harness, _make_proposal(harness, "prop_flat", "# flat\n" + unchanged_text))
    c_bad = materialize(harness, _make_proposal(harness, "prop_bad", "# bad\n" + unchanged_text))

    cfg = Screening(strategy="minibatch", keep=1, minibatch_size=6, seed=7)
    kept, audit = screen(
        cfg,
        [c_good, c_flat, c_bad],
        dev,
        baseline,
        replay=lambda pid, _tids: {"prop_good": 2, "prop_flat": 0, "prop_bad": -1}[pid],
    )
    assert kept == {"prop_good"}
    assert audit["strategy"] == "minibatch"
    assert len(audit["stages"]) == 1
    stage = audit["stages"][0]
    assert stage["minibatch_size"] == 6
    assert stage["kept"] == ["prop_good"]
    # 2 dropped candidates * 6 tasks + 1 kept * len(dev.tasks)
    assert audit["candidate_task_pairs"] == 2 * 6 + len(dev.tasks)


def test_minibatch_seed_offset_rotates_sample_without_altering_scope_settings(
    harness: Harness, dev: Dataset
) -> None:
    baseline = evaluate(harness, dev)
    unchanged_text = harness.read(CONSTRAINTS)
    c1 = materialize(harness, _make_proposal(harness, "prop_1", "# v1\n" + unchanged_text))
    cfg = Screening(strategy="minibatch", keep=1, minibatch_size=4, seed=0)

    _, audit0 = screen(cfg, [c1], dev, baseline, replay=lambda _p, _t: 0, seed_offset=0)
    _, audit1 = screen(cfg, [c1], dev, baseline, replay=lambda _p, _t: 0, seed_offset=1)
    assert audit0["stages"][0]["task_ids"] != audit1["stages"][0]["task_ids"]

    # Search settings stay aligned with asdict(Screening()) for ExperienceScope compatibility.
    gate = load_gate()
    assert _search_settings(Screening(strategy="full"), gate, False, False)["strategy"] == "full"
    assert _search_settings(cfg, gate, False, False)["minibatch_size"] == 4


def test_minibatch_screening_works_on_stochastic_adapter_and_saves_calls(
    harness: Harness, dev: Dataset, selection: Dataset, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hel.core.adapter import get_adapter

    adapter = get_adapter(harness.manifest.adapter)
    monkeypatch.setattr(adapter, "deterministic", False)

    fixed_text = harness.read(CONSTRAINTS).replace(
        'negation_handling: "off"', "negation_handling: filter"
    )
    unchanged_text = harness.read(CONSTRAINTS)

    class _MiniProposer:
        name = "test-mini"
        learns_from_history = True

        def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
            return [
                _make_proposal(harness, "prop_good", fixed_text),
                _make_proposal(harness, "prop_noop", "# noop\n" + unchanged_text),
            ][:count]

    cfg = Screening(strategy="minibatch", keep=1, minibatch_size=6, seed=0)
    result = run_round(
        harness, dev, selection, _MiniProposer(), load_gate(), count=2, screening=cfg
    )
    assert result.decision.decision == "WINNER"
    stages = {v.proposal_id: v.stage for v in result.decision.verdicts}
    assert stages["prop_noop"] == "screened_out"
    assert stages["prop_good"] == "eligible"

    # Also verify multi-round evolve() works with minibatch + lineage_memory on stochastic adapter.
    evo = evolve(
        harness,
        dev,
        selection,
        _MiniProposer(),
        load_gate(),
        max_rounds=2,
        count=2,
        screening=replace(cfg, seed=1),
        lineage_memory=True,
    )
    assert evo.final.sha != harness.sha


def test_minibatch_validation_rejects_size_below_two() -> None:
    with pytest.raises(ValueError, match="minibatch_size"):
        Screening(strategy="minibatch", minibatch_size=1)


def test_coupled_minibatch_aligns_proposer_evidence_and_records_screened_history(
    harness: Harness, dev: Dataset, selection: Dataset
) -> None:
    from hel.core.util import read_json

    unchanged_text = harness.read(CONSTRAINTS)
    seen_focus: list[dict[str, object]] = []
    seen_trace_ids: list[set[str]] = []
    seen_history_counts: list[int] = []

    class _NoopProposer:
        name = "test-coupled-noop"
        learns_from_history = True

        def __init__(self) -> None:
            self.call = 0

        def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
            self.call += 1
            seen_focus.append(dict(context.evidence.constraints.get("minibatch_focus", {})))
            seen_trace_ids.append(
                {t for cluster in context.evidence.clusters for t in cluster.trace_ids}
            )
            seen_history_counts.append(len(context.history))
            return [
                _make_proposal(
                    harness,
                    f"prop_noop_{self.call}_{idx}",
                    f"# noop {self.call}-{idx}\n" + unchanged_text,
                )
                for idx in range(count)
            ]

    cfg = Screening(strategy="minibatch", keep=1, minibatch_size=4, seed=11)
    evo = evolve(
        harness,
        dev,
        selection,
        _NoopProposer(),
        load_gate(),
        max_rounds=2,
        count=2,
        patience=2,
        screening=cfg,
    )
    assert len(evo.rounds) == 2
    for idx, rr in enumerate(evo.rounds):
        scr = read_json(rr.directory / "screening.json")
        screened_task_ids = scr["stages"][0]["task_ids"]
        # Proposer saw the exact same task_ids that screen() evaluated.
        assert seen_focus[idx]["task_ids"] == screened_task_ids
        assert seen_trace_ids[idx], "coupled minibatch must pass minibatch failure traces"
        # Screened-out candidates are recorded in attempts so round 2 has memory.
        assert len(rr.attempts) == 2
        assert all("DEV minibatch" in a.outcome for a in rr.attempts)
    # Round 1 saw 0 history; Round 2 saw the 2 screened-out attempts from Round 1.
    assert seen_history_counts == [0, 2]
    # Round 1 and Round 2 rotated to different minibatch task subsets.
    assert seen_focus[0]["task_ids"] != seen_focus[1]["task_ids"]
