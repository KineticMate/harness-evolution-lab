"""Shared legal edits for P14.2b. This module never chooses an action."""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy

import yaml

from hel.adapters.search.policies import CONSTRAINTS, FALLBACK, RETRIEVAL, REWRITE, ROUTING
from hel.adapters.search.text import is_dimension, tokenize
from hel.core.types import PredictedEffect, Proposal
from hel.core.util import canonical_json, sha256_text, short_id


def vocabulary(pack):
    """Learn a term table only from this run's initial DEV diagnostics."""
    votes = defaultdict(Counter)
    for cluster in pack.clusters:
        if cluster.category not in {"vocabulary_gap", "no_results", "retrieval_miss"}:
            continue
        for example in cluster.examples:
            for term in example.get("unknown_terms", []):
                for group in example.get("missed_groups", []):
                    for title in group["titles"]:
                        votes[term].update(
                            t
                            for t in dict.fromkeys(tokenize(title))
                            if t != term
                            and not is_dimension(t)
                            and not t.isdigit()
                            and t not in {"pack", "roll", "box", "sheet", "size", "per", "x"}
                        )
    return {
        term: [t for t, _ in counts.most_common(3)]
        for term, counts in sorted(votes.items())
        if counts
    }


def policies(harness):
    return {key: harness.yaml(key) for key in harness.manifest.allowed_mutations}


def identity(values):
    return sha256_text(canonical_json(values))


def actions(parent, terms, seen):
    """Compile data-only actions. Avoid semantic duplicates even across lineages."""
    cfg = policies(parent)
    used = seen | {identity(cfg)}
    result = {}

    def offer(name, path, policy):
        signature = identity({**cfg, path: policy})
        if signature in used:
            return
        used.add(signature)
        result[name] = Proposal(
            proposal_id=short_id("p14b", parent.sha, name),
            base_harness_sha=parent.sha,
            mechanism=name,
            hypothesis=f"Test {name} on this parent",
            evidence_trace_ids=[],
            predicted_effect=PredictedEffect(
                expected_delta_pp=0, target_failure="unspecified", possible_regressions=[]
            ),
            edits={
                path: yaml.safe_dump(policy, sort_keys=False, default_flow_style=None, width=100)
            },
        )

    offer("constraint-filter", CONSTRAINTS, {**cfg[CONSTRAINTS], "negation_handling": "filter"})
    offer("fallback-expand", FALLBACK, {**cfg[FALLBACK], "enabled": True})
    rewrite = cfg[REWRITE]
    offer(
        "mined-expansions", REWRITE, {**rewrite, "expansions": {**terms, **rewrite["expansions"]}}
    )
    for value in (0.2, 0.8, 1.0):
        offer(f"expansion-weight-{value}", REWRITE, {**rewrite, "expansion_weight": value})
    routing = cfg[ROUTING]
    rules = routing["rules"]
    if routing["default_route"] != "broad":
        offer(
            "broad-default-routing",
            ROUTING,
            {
                **routing,
                "default_route": "broad",
                "rules": [{"when": "has_dimension", "route": "precise"}, *rules],
            },
        )
    if not any(r["when"] == "has_generic_cue" for r in rules):
        offer(
            "generic-cue-routing",
            ROUTING,
            {
                **routing,
                "generic_cues": ["something", "stuff", "things", "supplies", "need", "what"],
                "rules": [*rules, {"when": "has_generic_cue", "route": "broad"}],
            },
        )
    for cap in (1, 2, 3):
        data = deepcopy(routing)
        data["routes"]["precise"].update(diversify=True, max_per_category=cap)
        offer(f"diversify-precise-{cap}", ROUTING, data)
    retrieval = cfg[RETRIEVAL]
    for field, values in {
        "title": (1, 3),
        "description": (0, 1, 2),
        "attributes": (0.5, 2),
        "category": (0.5, 2),
    }.items():
        for value in values:
            data = deepcopy(retrieval)
            data["field_weights"][field] = float(value)
            name = (
                "description-weight"
                if (field, value) == ("description", 1)
                else f"weight-{field}-{value}"
            )
            offer(name, RETRIEVAL, data)
    for param, values in {"k1": (0.5, 2), "b": (0.25, 1)}.items():
        for value in values:
            offer(f"bm25-{param}-{value}", RETRIEVAL, {**retrieval, param: float(value)})
    return result
