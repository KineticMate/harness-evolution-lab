"""Induce literal infixes from replicated DEV failures and enumerate bounded rules."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from itertools import product
from typing import Any

import yaml

from hel.adapters.search.policies import CONSTRAINTS, SpanRule, load_policies
from hel.adapters.search.text import STOPWORDS, tokenize
from hel.core.harness import Harness
from hel.core.types import PredictedEffect, Proposal, ScoredRun
from hel.core.util import short_id


def _infixes(query: str) -> set[str]:
    # Only use verbatim content between nonempty token spans. Never emit an ID,
    # product table, regular expression, or complete query as a learned feature.
    text = query.lower()
    result = set()
    for start in re.finditer(r"\b[a-z]", text):
        if not tokenize(text[: start.start()]):
            continue
        for pattern in _MARKERS:
            match = pattern.match(text, start.start())
            if match and tokenize(text[match.end() :]):
                result.add(match.group())
    return result


_MARKERS = [re.compile(r"\b[a-z]{1,24}(?: [a-z]{1,24}){" + str(n) + r"}\b") for n in range(3)]


def infer_markers(
    rows: Sequence[ScoredRun],
    repair_ids: Sequence[str],
    known: Iterable[str],
    product_words: set[str],
) -> dict[str, int]:
    """Require recurrence across families and reject cues common in clean controls."""
    if any(r.task.split != "dev" for r in rows):
        raise ValueError("Rule induction requires DEV")
    requested = set(repair_ids)
    if not requested:
        return {}
    if not requested <= {r.task.id for r in rows if not r.score.success and r.score.forbidden_hits}:
        raise ValueError("Unverified failure supplied to induction")
    existing = set(known)
    supported: dict[str, set[str]] = defaultdict(set)
    controls: set[str] = set()
    for r in rows:
        if r.task.id in requested:
            for marker in _infixes(r.task.query):
                supported[marker].add(r.task.family_id)
        elif r.score.success and not r.task.forbidden:
            controls.update(_infixes(r.task.query))
    eligible = {}
    for marker, families in supported.items():
        if len(families) < 2 or marker in controls:
            continue
        if marker not in existing:
            if marker in STOPWORDS or set(tokenize(marker)) & product_words:
                continue
            if not tokenize(marker):
                continue
        eligible[marker] = families
    # Prefer the complete recurring connective to its constituent tokens.
    # A shorter cue already supported across more families subsumes its variants.
    result: dict[str, int] = {}
    for marker in sorted(eligible, key=lambda m: (-len(eligible[m]), -len(m), m)):
        words = f" {marker} "
        if any(f" {m} " in words or words in f" {m} " for m in result):
            continue
        result[marker] = len(eligible[marker])
        if len(result) == 8:
            break
    # The interpreter only consumes the first matching boundary. Tokens that
    # occur exclusively inside an already delimited clause have no evidence
    # as independent cues, even when they are frequent in failing queries.
    if not result:
        return {}
    first: dict[str, set[str]] = defaultdict(set)
    alternatives = "|".join(re.escape(m) for m in sorted(result, key=len, reverse=True))
    for row in rows:
        if row.task.id in requested:
            hit = re.search(rf"\b(?:{alternatives})\b", row.task.query.lower())
            if hit:
                first[hit.group()].add(row.task.family_id)
    return {m: len(first[m]) for m in result if len(first[m]) >= 2}


def propose_rules(
    parent: Harness,
    rows: Sequence[ScoredRun],
    diagnosis: dict[str, Any],
    product_words: set[str],
) -> tuple[dict[str, int], list[Proposal]]:
    """Select the grammar from observed failure location. No effect means no edit."""
    if diagnosis.get("target") != "constraints":
        return {}, []
    if not rows or any(r.run.harness_sha != parent.sha for r in rows):
        raise ValueError("Evidence and parent differ")
    cfg = load_policies(parent).constraints
    if cfg.negation_handling != "filter" or cfg.span_rule is not None:
        return {}, []
    ids = diagnosis["repair_ids"]
    if not ids:
        return {}, []
    # Once a repeated gap is proven, use all DEV examples of that violation
    # to estimate marker support. Require an anchor in the irreducible set.
    examples = [r.task.id for r in rows if not r.score.success and r.score.forbidden_hits]
    if not set(ids) <= set(examples):
        raise ValueError("Unverified anchor supplied to induction")
    anchors = {m for r in rows if r.task.id in ids for m in _infixes(r.task.query)}
    markers = {
        m: n
        for m, n in infer_markers(rows, examples, cfg.negation_cues, product_words).items()
        if m in anchors
    }
    if not markers:
        return {}, []
    proposals = []
    for phase, width, protect in product(("query", "results"), (1, 2, 4, 8), (True, False)):
        rule = SpanRule(phase=phase, markers=list(markers), width=width, protect_shared=protect)
        value = {**parent.yaml(CONSTRAINTS), "span_rule": rule.model_dump()}
        edit = yaml.safe_dump(value, sort_keys=False, default_flow_style=None, width=100)
        proposals.append(
            Proposal(
                proposal_id=short_id("span", parent.sha, edit),
                base_harness_sha=parent.sha,
                mechanism="induced-span",
                hypothesis="Separate conflicting search terms at recurring DEV boundaries",
                evidence_trace_ids=[r.run.trace_id for r in rows if r.task.id in ids][:8],
                predicted_effect=PredictedEffect(
                    expected_delta_pp=0, target_failure="constraint_lost"
                ),
                edits={CONSTRAINTS: edit},
            )
        )
    return markers, proposals
