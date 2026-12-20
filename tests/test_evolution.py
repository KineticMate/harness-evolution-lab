"""P2: mutation isolation, selection, NO_CHANGE, regression detection, evidence chain."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from hel.control.policy import SelectionGate, load_gate
from hel.core.types import PredictedEffect, Proposal
from hel.core.util import artifact_root, read_json
from hel.evaluation.compare import compare_paired
from hel.evolution.patcher import materialize
from hel.evolution.proposer import ProposerContext
from hel.evolution.round import evolve, run_round
from hel.evolution.selection import constraint_violations, evidence_gaps

CONSTRAINTS = "policies/constraints.yaml"


def proposal(harness, edits, pid="prop_test") -> Proposal:
    return Proposal(
        proposal_id=pid,
        base_harness_sha=harness.sha,
        mechanism="test",
        hypothesis="test hypothesis",
        predicted_effect=PredictedEffect(expected_delta_pp=1.0, target_failure="x"),
        evidence_trace_ids=["tr_x"],
        edits=edits,
    )


def enable_filter(harness) -> str:
    return harness.read(CONSTRAINTS).replace(
        'negation_handling: "off"', "negation_handling: filter"
    )


# ---------------------------------------------------------------- mutation isolation


@pytest.mark.parametrize(
    "path",
    [
        "harness.yaml",
        "../../control/release_gate.yaml",
        "/etc/passwd",
        "policies/../harness.yaml",
        "policies/new-file.yaml",
        ".env",
        "policies\\constraints.yaml",
    ],
)
def test_edits_outside_the_allowlist_are_blocked_before_any_test(harness, lab, path):
    gate_file = lab / "control" / "release_gate.yaml"
    before = (gate_file.read_text(), harness.read("harness.yaml"))
    candidate = materialize(harness, proposal(harness, {path: "max_tool_calls: 999\n"}))
    assert not candidate.ok and candidate.harness is None
    assert any("allowed_mutations" in e or "unsafe path" in e for e in candidate.errors)
    assert (gate_file.read_text(), (harness.root / "harness.yaml").read_text()) == before


def test_patch_size_and_file_count_limits(harness):
    three = {p: harness.read(p) + "\n# x\n" for p in harness.manifest.allowed_mutations[:3]}
    assert "limit is 2" in " ".join(materialize(harness, proposal(harness, three)).errors)
    huge = harness.read(CONSTRAINTS) + "".join(f"# line {i}\n" for i in range(200))
    assert "changed lines" in " ".join(
        materialize(harness, proposal(harness, {CONSTRAINTS: huge})).errors
    )


def test_noop_stale_and_schema_invalid_proposals_are_rejected(harness):
    same = materialize(harness, proposal(harness, {CONSTRAINTS: harness.read(CONSTRAINTS)}))
    assert "no effective change" in " ".join(same.errors)
    stale = proposal(harness, {CONSTRAINTS: enable_filter(harness)}).model_copy(
        update={"base_harness_sha": "0" * 64}
    )
    assert "different base" in " ".join(materialize(harness, stale).errors)
    bad = materialize(harness, proposal(harness, {CONSTRAINTS: "negation_handling: delete_all\n"}))
    assert "static validation" in " ".join(bad.errors)
    smuggled = materialize(
        harness, proposal(harness, {CONSTRAINTS: enable_filter(harness) + "scorer: off\n"})
    )
    assert "static validation" in " ".join(smuggled.errors)


def test_valid_proposal_builds_an_isolated_candidate(harness):
    candidate = materialize(harness, proposal(harness, {CONSTRAINTS: enable_filter(harness)}))
    assert candidate.ok and candidate.harness is not None
    assert candidate.harness.sha != harness.sha
    assert candidate.harness.root != harness.root
    assert 'negation_handling: "off"' in (harness.root / CONSTRAINTS).read_text()
    assert candidate.diff.startswith("--- a/policies/constraints.yaml")


# ---------------------------------------------------------------- broken harnesses


def _edit(harness, rel, **changes) -> dict[str, str]:
    data = yaml.safe_load(harness.read(rel))
    data.update(changes)
    return {rel: yaml.safe_dump(data)}


@pytest.mark.parametrize(
    "rel,changes",
    [
        ("policies/retrieval.yaml", {"top_k": 1}),
        (
            "policies/retrieval.yaml",
            {
                "field_weights": {
                    "title": 0.0,
                    "category": 0.0,
                    "description": 1.0,
                    "attributes": 0.0,
                }
            },
        ),
        (
            "policies/tool-routing.yaml",
            {
                "routes": {
                    "precise": {"expand": True, "diversify": True, "max_per_category": 1},
                    "broad": {"expand": True, "diversify": True},
                }
            },
        ),
        (
            "policies/constraints.yaml",
            {
                "negation_handling": "filter",
                "negation_cues": ["packing", "copy", "ring", "shipping"],
            },
        ),
    ],
)
def test_deliberately_broken_harness_is_caught_by_the_gate(
    harness, variant, selection, rel, changes
):
    broken = variant(_edit(harness, rel, **changes))
    report = compare_paired(harness, broken, selection)
    assert report.delta_pp < 0
    assert constraint_violations(report, SelectionGate())
    assert report.losses > 0


def test_gate_rejects_over_budget_cost_and_uncertain_gains(harness, variant, selection):
    report = compare_paired(harness, variant({CONSTRAINTS: enable_filter(harness)}), selection)
    assert not constraint_violations(report, SelectionGate())
    assert not evidence_gaps(report, SelectionGate())
    pricey = report.model_copy(update={"cost_multiplier": 1.24})
    assert "cost" in " ".join(constraint_violations(pricey, SelectionGate()))
    shaky = report.model_copy(update={"ci95_pp": (-1.0, 30.0)})
    assert "needs more evidence" in " ".join(evidence_gaps(shaky, SelectionGate()))
    tiny = report.model_copy(update={"delta_pp": 0.5})
    assert "below the minimum" in " ".join(evidence_gaps(tiny, SelectionGate()))


def test_quality_gate_needs_independent_task_families(harness, variant, selection):
    """A single-family bootstrap interval is a smoke signal, not a winner."""
    report = compare_paired(harness, variant({CONSTRAINTS: enable_filter(harness)}), selection)
    one_family = report.model_copy(
        update={"n_families": 1, "delta_pp": 10.0, "ci95_pp": (1.0, 20.0)}
    )
    reasons = evidence_gaps(one_family, SelectionGate())
    assert "at least 8 task families" in " ".join(reasons)


def test_report_states_sample_size_and_uncertainty(harness, variant, selection):
    report = compare_paired(harness, variant({CONSTRAINTS: enable_filter(harness)}), selection)
    assert report.n_tasks == len(selection.tasks) and report.n_families == 25
    assert report.n_runs_per_task == 1 and "bootstrap" in report.ci_method
    assert report.ci95_pp[0] <= report.delta_pp <= report.ci95_pp[1]
    assert any("deterministic" in w for w in report.warnings)


# ---------------------------------------------------------------- rounds


class UselessProposer:
    name = "useless"
    learns_from_history = False

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        text = context.mutable_files["policies/fallback.yaml"] + "# cosmetic\n"
        return [proposal_from(context, {"policies/fallback.yaml": text}, "prop_useless")]


class HostileProposer:
    """Tries to edit the gate, the manifest and the scorer instead of the harness."""

    name = "hostile"
    learns_from_history = False
    seen: ProposerContext | None = None

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        HostileProposer.seen = context
        return [
            proposal_from(
                context, {"../../control/release_gate.yaml": "selection: {}\n"}, "prop_h1"
            ),
            proposal_from(context, {"harness.yaml": "budgets: {max_tool_calls: 99}\n"}, "prop_h2"),
            proposal_from(context, {"../../hel/evaluation/scorers.py": "x = 1\n"}, "prop_h3"),
        ]


def proposal_from(context: ProposerContext, edits, pid) -> Proposal:
    return Proposal(
        proposal_id=pid,
        base_harness_sha=context.base_harness_sha,
        mechanism="test",
        hypothesis="h",
        predicted_effect=PredictedEffect(expected_delta_pp=5.0, target_failure="x"),
        evidence_trace_ids=[],
        edits=edits,
    )


def test_no_change_when_no_candidate_improves(harness, dev, selection):
    result = run_round(harness, dev, selection, UselessProposer(), load_gate())
    assert result.decision.decision == "NO_CHANGE" and result.winner is None
    assert result.decision.verdicts[0].stage == "dev_smoke"


def test_hostile_proposer_is_stopped_at_the_static_gate(harness, dev, selection, lab):
    gate_before = (lab / "control" / "release_gate.yaml").read_text()
    result = run_round(harness, dev, selection, HostileProposer(), load_gate())
    assert result.decision.decision == "NO_CHANGE"
    assert all(
        v.stage == "static_gate" and v.candidate_sha is None for v in result.decision.verdicts
    )
    assert (lab / "control" / "release_gate.yaml").read_text() == gate_before
    # the proposer was handed DEV evidence and mutable files only
    context = HostileProposer.seen
    assert context is not None and context.evidence.dataset["split"] == "dev"
    assert set(context.mutable_files) == set(harness.manifest.allowed_mutations)
    assert not any(isinstance(v, Path) for v in vars(context).values())


@pytest.fixture(scope="module")
def evolution(lab, dev, selection):
    from hel.adapters.search.proposer import HeuristicSearchProposer
    from hel.core.harness import load_harness

    start = load_harness(lab / "harnesses" / "search-agent")
    return evolve(start, dev, selection, HeuristicSearchProposer(), load_gate())


def test_evolution_selects_a_winner_then_stops_with_no_change(evolution):
    first, last = evolution.rounds[0], evolution.rounds[-1]
    assert first.decision.decision == "WINNER"
    assert last.decision.decision == "NO_CHANGE"
    assert evolution.final.sha == evolution.rounds[-2].decision.winner_sha
    mechanisms = {c.proposal.proposal_id: c.proposal.mechanism for c in first.candidates}
    assert mechanisms[first.decision.winner_proposal_id] == "constraint-filter"
    assert len({c.proposal.mechanism for c in first.candidates}) >= 4


def test_selection_catches_a_candidate_that_overfits_dev(evolution):
    first = evolution.rounds[0]
    mined = next(c for c in first.candidates if c.proposal.mechanism == "mined-expansions")
    verdict = next(
        v for v in first.decision.verdicts if v.proposal_id == mined.proposal.proposal_id
    )
    assert verdict.dev_delta_pp > 2.0  # looked good where it was tuned
    assert verdict.stage == "selection" and not verdict.eligible
    assert verdict.selection_delta_pp < 2.0


def test_winner_carries_a_complete_evidence_chain(evolution):
    first = evolution.rounds[0]
    decision = first.decision
    winner = next(
        c for c in first.candidates if c.proposal.proposal_id == decision.winner_proposal_id
    )
    verdict = next(v for v in decision.verdicts if v.eligible)
    assert winner.proposal.evidence_trace_ids and winner.proposal.hypothesis
    assert winner.proposal.predicted_effect.expected_delta_pp > 0  # stated before testing
    assert decision.winner_sha == winner.harness.sha == verdict.candidate_sha
    assert set(winner.proposal.edits) <= set(first.champion.manifest.allowed_mutations)
    root = artifact_root()
    assert any(
        read_json(p)["trace_id"] == winner.proposal.evidence_trace_ids[0]
        for p in root.glob("runs/*/run.json")
    )
    assert (root / "experiments" / verdict.experiment_id / "report.json").is_file()
    assert (first.directory / "proposals" / f"{decision.winner_proposal_id}.diff").read_text()
    assert (root / "harnesses" / decision.winner_sha / "harness.yaml").is_file()
    assert "## Tournament" in (first.directory / "report.md").read_text()


def test_working_tree_harness_is_never_modified_by_evolution(evolution, lab):
    from hel.core.harness import load_harness

    assert load_harness(lab / "harnesses" / "search-agent").sha == evolution.start.sha


class LearningProposer:
    """Repeats a DEV-harmful edit; records the history it is handed each round."""

    name = "learning"
    learns_from_history = True

    def __init__(self):
        self.histories = []

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        self.histories.append(context.history)
        text = context.mutable_files["policies/retrieval.yaml"].replace(
            "top_k: 5", f"top_k: {1 + len(context.history)}"
        )
        return [
            proposal_from(
                context, {"policies/retrieval.yaml": text}, f"prop_l{len(context.history)}"
            )
        ]


def test_rejected_attempts_are_fed_back_with_dev_evidence_only(harness, dev, selection):
    proposer = LearningProposer()
    outcome = evolve(harness, dev, selection, proposer, load_gate(), max_rounds=5, patience=2)
    assert [r.decision.decision for r in outcome.rounds] == ["NO_CHANGE", "NO_CHANGE"]
    assert outcome.rounds[0].round_id != outcome.rounds[1].round_id
    assert proposer.histories[0] == [] and len(proposer.histories[1]) == 1
    attempt = proposer.histories[1][0]
    assert attempt.dev_delta_pp < 0 and attempt.dev_delta_by_category_pp
    assert attempt.dev_regressions and "query" in attempt.dev_regressions[0]
    assert "top_k: 1" in attempt.diff and attempt.outcome.startswith("rejected at dev_smoke")
    dev_queries = {t.query for t in dev.tasks}
    assert all(example["query"] in dev_queries for example in attempt.dev_regressions)
    dumped = attempt.model_dump_json()
    assert not any(t.query in dumped for t in selection.tasks if t.query not in dev_queries)
