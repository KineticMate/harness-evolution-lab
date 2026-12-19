"""Rule-based proposer for the search harness.

Each strategy targets one failure cluster with one mechanism and states a
prediction before any test is run. It is intentionally simple and deterministic:
it makes the whole loop reproducible without an API key and gives a baseline that
an LLM-backed proposer has to beat. It sees only the Evidence Pack (DEV) and the
mutable policy files.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import yaml

from hel.adapters.search.policies import CONSTRAINTS, FALLBACK, RETRIEVAL, REWRITE, ROUTING
from hel.adapters.search.text import is_dimension, raw_tokens, tokenize
from hel.core.types import FailureCluster, PredictedEffect, Proposal
from hel.core.util import short_id
from hel.evolution.proposer import ProposerContext

# What an LLM proposer needs to know about the editable surface. Field names and
# ranges mirror hel/adapters/search/policies.py; unknown keys are rejected.
SURFACE_GUIDE = """The executor is a product search agent over a fixed catalog. It returns 5 items.
Pipeline: constraint extraction -> routing -> query rewrite -> catalog_search (field-weighted
BM25 over title/category/description/attributes) -> constraint filter -> fallback ->
diversification -> top 5. Tokens are lower-cased and lightly stemmed (plural s, -ing, -ed).

policies/query-rewrite.yaml
  expansions: {term: [extra terms]}  a query token adds these terms to the search
  expansion_weight: 0..1             weight of added terms (original terms weigh 1)
  max_expansion_terms: 0..16
policies/tool-routing.yaml
  default_route: name of a route
  rules: [{when: has_dimension|has_attribute|has_generic_cue|always, route: name}]  first match
  routes: {name: {expand: bool, diversify: bool, max_per_category: 1..5}}
  attribute_terms: [words]  has_attribute is true when a query token is one of them
  generic_cues: [words]     has_generic_cue is true when the raw query contains one
policies/constraints.yaml
  negation_handling: "off"|filter    filter removes items matching a negated term
  negation_cues: [words before the term]   suffix_cues: [words after the term]
  match_fields: subset of [material, title]
policies/retrieval.yaml
  k1: 0.1..3   b: 0..1   field_weights: {title, category, description, attributes}
  candidate_pool: 5..50   top_k: 1..5
policies/fallback.yaml
  enabled: bool  min_results: 0..20  min_top_score: >=0  strategy: force_expand
  when the first search is weak, search again with expansions forced on

Success per task: enough of the wanted product kinds appear in the top 5 and no
forbidden item (one that violates a stated negative constraint) appears."""

GENERIC_CUE_CANDIDATES = ["something", "stuff", "things", "supplies", "need", "what"]
_NOISE = {"pack", "roll", "box", "sheet", "size", "per", "x"}


def _dump(data: dict[str, Any], original: str = "") -> str:
    """Serialise a policy, keeping the leading comment block of the original file."""
    header = ""
    for line in original.splitlines(keepends=True):
        if not line.startswith("#"):
            break
        header += line
    return header + yaml.safe_dump(data, sort_keys=False, default_flow_style=None, width=100)


class HeuristicSearchProposer:
    name = "heuristic-search-v1"
    learns_from_history = False

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        clusters = {c.category: c for c in context.evidence.clusters}
        proposals = [
            p
            for build in (
                self._constraint_filter,
                self._mined_expansions,
                self._generic_cue_routing,
                self._broad_default_routing,
                self._description_weight,
                self._skip_redundant_fallback,
            )
            if (p := build(context, clusters)) is not None
        ]
        goal = context.evidence.constraints.get("gate", {}).get("objective", "quality")
        priority = {
            "cost": "skip-redundant-fallback",
            "latency": "skip-redundant-fallback",
            "balanced": "skip-redundant-fallback",
            "safety": "constraint-filter",
        }.get(goal)
        proposals.sort(
            key=lambda p: (
                p.mechanism != priority,
                -p.predicted_effect.expected_delta_pp,
                p.proposal_id,
            )
        )
        return proposals[:count]

    # ------------------------------------------------------------------ helpers

    def _proposal(
        self,
        context: ProposerContext,
        mechanism: str,
        hypothesis: str,
        clusters: list[FailureCluster],
        fix_rate: float,
        regressions: list[str],
        edits: dict[str, str],
    ) -> Proposal:
        count = sum(c.count for c in clusters)
        sample = max(1, clusters[0].sample_size)
        return Proposal(
            proposal_id=short_id("prop", context.base_harness_sha, mechanism),
            base_harness_sha=context.base_harness_sha,
            mechanism=mechanism,
            hypothesis=hypothesis,
            predicted_effect=PredictedEffect(
                expected_delta_pp=round(100 * fix_rate * count / sample, 1),
                target_failure="+".join(c.category for c in clusters),
                possible_regressions=regressions,
            ),
            evidence_trace_ids=[t for c in clusters for t in c.trace_ids][:8],
            edits=edits,
        )

    @staticmethod
    def _yaml(context: ProposerContext, rel: str) -> dict[str, Any] | None:
        text = context.mutable_files.get(rel)
        return yaml.safe_load(text) if text is not None else None

    # --------------------------------------------------------------- strategies

    def _constraint_filter(
        self, context: ProposerContext, clusters: dict[str, FailureCluster]
    ) -> Proposal | None:
        cluster = clusters.get("constraint_lost")
        policy = self._yaml(context, CONSTRAINTS)
        if cluster is None or policy is None or policy.get("negation_handling") == "filter":
            return None
        policy["negation_handling"] = "filter"
        return self._proposal(
            context,
            "constraint-filter",
            "Negated attributes ('without pvc', 'latex-free') are treated as positive query "
            "terms. Extracting them and filtering matching items will remove forbidden results.",
            [cluster],
            0.8,
            ["queries where 'no'/'not' is not an attribute negation"],
            {CONSTRAINTS: _dump(policy, context.mutable_files[CONSTRAINTS])},
        )

    def _mined_expansions(
        self, context: ProposerContext, clusters: dict[str, FailureCluster]
    ) -> Proposal | None:
        used = [
            clusters[c] for c in ("vocabulary_gap", "no_results", "retrieval_miss") if c in clusters
        ]
        policy = self._yaml(context, REWRITE)
        if not used or policy is None:
            return None
        votes: dict[str, Counter[str]] = {}
        for cluster in used:
            for example in cluster.examples:
                anchors = example.get("unknown_terms") or []
                for anchor in anchors:
                    counter = votes.setdefault(anchor, Counter())
                    for group in example.get("missed_groups", []):
                        for title in group["titles"]:
                            counter.update(
                                t
                                for t in dict.fromkeys(tokenize(title))
                                if not is_dimension(t) and not t.isdigit() and t not in _NOISE
                            )
        expansions: dict[str, list[str]] = dict(policy.get("expansions") or {})
        added = 0
        for anchor in sorted(votes):
            best = [t for t, _ in votes[anchor].most_common(3) if t != anchor]
            if best and anchor not in expansions:
                expansions[anchor] = best
                added += 1
        if not added:
            return None
        policy["expansions"] = expansions
        return self._proposal(
            context,
            "mined-expansions",
            "Users use words that never occur in the catalog. Mapping each unknown term to the "
            "most frequent title terms of the items it should have found closes the gap.",
            used,
            0.5,
            [
                "exact_product (extra terms may dilute precise queries)",
                "overfitting to DEV wording",
            ],
            {REWRITE: _dump(policy, context.mutable_files[REWRITE])},
        )

    def _routing_clusters(self, clusters: dict[str, FailureCluster]) -> list[FailureCluster]:
        return [clusters[c] for c in ("category_collapse", "retrieval_miss") if c in clusters]

    def _generic_cue_routing(
        self, context: ProposerContext, clusters: dict[str, FailureCluster]
    ) -> Proposal | None:
        used = self._routing_clusters(clusters)
        policy = self._yaml(context, ROUTING)
        if not used or policy is None:
            return None
        seen = {
            token
            for cluster in used
            for example in cluster.examples
            for token in raw_tokens(example.get("query", ""))
        }
        cues = [c for c in GENERIC_CUE_CANDIDATES if c in seen]
        if not cues or set(cues) <= set(policy.get("generic_cues") or []):
            return None
        policy["generic_cues"] = sorted(set(policy.get("generic_cues") or []) | set(cues))
        rules = [r for r in policy.get("rules") or [] if r.get("when") != "has_generic_cue"]
        policy["rules"] = [*rules, {"when": "has_generic_cue", "route": "broad"}]
        return self._proposal(
            context,
            "generic-cue-routing",
            "Open-ended requests ('something to ...', 'supplies for ...') need several product "
            "kinds, but one category fills the top five. Routing only queries with such cues to "
            "the diversified route should widen coverage without touching specific queries.",
            used,
            0.4,
            ["broad queries whose answers share a single category"],
            {ROUTING: _dump(policy, context.mutable_files[ROUTING])},
        )

    def _broad_default_routing(
        self, context: ProposerContext, clusters: dict[str, FailureCluster]
    ) -> Proposal | None:
        used = self._routing_clusters(clusters)
        policy = self._yaml(context, ROUTING)
        if not used or policy is None or policy.get("default_route") == "broad":
            return None
        policy["default_route"] = "broad"
        rules = [r for r in policy.get("rules") or [] if r.get("when") != "has_dimension"]
        policy["rules"] = [{"when": "has_dimension", "route": "precise"}, *rules]
        return self._proposal(
            context,
            "broad-default-routing",
            "Most failing queries have no size or code, so diversifying every query without a "
            "dimension should widen category coverage.",
            used,
            0.5,
            ["multi_variant (several items of one category are wanted)", "exact_product"],
            {ROUTING: _dump(policy, context.mutable_files[ROUTING])},
        )

    def _description_weight(
        self, context: ProposerContext, clusters: dict[str, FailureCluster]
    ) -> Proposal | None:
        cluster = clusters.get("ranking_miss")
        policy = self._yaml(context, RETRIEVAL)
        if cluster is None or policy is None:
            return None
        weights = dict(policy.get("field_weights") or {})
        if float(weights.get("description", 0.0)) >= 1.0:
            return None
        weights["description"] = 1.0
        policy["field_weights"] = weights
        return self._proposal(
            context,
            "description-weight",
            "Relevant items are retrieved but ranked low because the matching words sit in the "
            "description. Raising the description weight should lift them into the top five.",
            [cluster],
            0.5,
            ["exact_product (title matches lose relative weight)"],
            {RETRIEVAL: _dump(policy, context.mutable_files[RETRIEVAL])},
        )

    def _skip_redundant_fallback(
        self, context: ProposerContext, clusters: dict[str, FailureCluster]
    ) -> Proposal | None:
        """Offer a bounded cost optimisation only when the gate asks for it.

        The executor can perform a second catalogue request after a weak first
        result.  Turning that branch off is legal only when its policy is mutable.
        The selection gate still has to establish that success and safety do not
        regress, so this is a hypothesis rather than an assumed saving.
        """
        objective = context.evidence.constraints.get("gate", {}).get("objective")
        if objective not in {"cost", "latency", "balanced"}:
            return None
        policy = self._yaml(context, FALLBACK)
        if policy is None or not policy.get("enabled", False):
            return None
        policy["enabled"] = False
        headroom = context.evidence.constraints.get("dev_headroom", {})
        trace_ids = [
            row["trace_id"] for row in headroom.get("examples", []) if row["tool_calls"] > 1
        ]
        return Proposal(
            proposal_id=short_id("prop", context.base_harness_sha, "skip-redundant-fallback"),
            base_harness_sha=context.base_harness_sha,
            mechanism="skip-redundant-fallback",
            hypothesis=(
                "The fallback branch repeats catalogue retrieval after an intentionally weak "
                "first pass. Disabling it may remove a tool call while preserving the selected "
                "result set."
            ),
            predicted_effect=PredictedEffect(
                expected_delta_pp=0.0,
                target_failure="excess_fallback_cost",
                possible_regressions=[
                    "queries whose only relevant item comes from forced expansion"
                ],
            ),
            evidence_trace_ids=trace_ids,
            edits={FALLBACK: _dump(policy, context.mutable_files[FALLBACK])},
        )
