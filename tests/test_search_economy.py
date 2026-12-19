"""A cost objective can remove an observed redundant search fallback."""

from __future__ import annotations

from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.core.types import EvidencePack
from hel.evaluation.runner import evaluate
from hel.evolution.proposer import ProposerContext


def _context(harness, objective: str) -> ProposerContext:
    evidence = EvidencePack(
        harness_sha=harness.sha,
        dataset={"split": "dev"},
        baseline_metrics={},
        clusters=[],
        constraints={"gate": {"objective": objective}},
    )
    return ProposerContext(evidence, harness.manifest, harness.sha, harness.files)


def _aggressive_fallback() -> str:
    return """enabled: true
min_results: 20
min_top_score: 0.0
strategy: force_expand
"""


def _unexpanded_routing() -> str:
    return """default_route: precise
rules: []
routes:
  precise:
    expand: false
    diversify: false
  broad:
    expand: true
    diversify: true
    max_per_category: 2
attribute_terms: []
generic_cues: []
"""


def _successes(rows):
    return [(row.task.id, row.score.success, row.score.forbidden_hits) for row in rows]


def test_cost_proposal_removes_real_fallback_without_dev_or_selection_loss(
    variant, dev, selection
) -> None:
    """The result is measured on both public splits, not inferred from the policy."""
    costly = variant(
        {
            "policies/fallback.yaml": _aggressive_fallback(),
            "policies/tool-routing.yaml": _unexpanded_routing(),
        }
    )
    proposer = HeuristicSearchProposer()
    proposal = next(
        proposal
        for proposal in proposer.propose(_context(costly, "cost"), 10)
        if proposal.mechanism == "skip-redundant-fallback"
    )
    cheaper = variant(
        {
            "policies/fallback.yaml": proposal.edits["policies/fallback.yaml"],
            "policies/tool-routing.yaml": _unexpanded_routing(),
        }
    )

    costly_dev, cheaper_dev = evaluate(costly, dev), evaluate(cheaper, dev)
    costly_selection, cheaper_selection = evaluate(costly, selection), evaluate(cheaper, selection)

    assert _successes(cheaper_dev) == _successes(costly_dev)
    assert _successes(cheaper_selection) == _successes(costly_selection)
    costly_calls = sum(row.run.tool_calls for row in costly_dev + costly_selection)
    cheaper_calls = sum(row.run.tool_calls for row in cheaper_dev + cheaper_selection)
    assert cheaper_calls < costly_calls
    assert sum(row.run.cost_units for row in cheaper_dev + cheaper_selection) < sum(
        row.run.cost_units for row in costly_dev + costly_selection
    )


def test_fallback_economy_is_not_proposed_for_quality_or_disabled_fallback(harness) -> None:
    proposer = HeuristicSearchProposer()
    assert all(
        proposal.mechanism != "skip-redundant-fallback"
        for proposal in proposer.propose(_context(harness, "quality"), 10)
    )
    assert all(
        proposal.mechanism != "skip-redundant-fallback"
        for proposal in proposer.propose(_context(harness, "cost"), 10)
    )
