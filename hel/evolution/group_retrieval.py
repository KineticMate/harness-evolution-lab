"""Generate compact expansions for product groups missing before ranking."""

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

import yaml

from hel.adapters.search.policies import REWRITE
from hel.adapters.search.text import is_dimension, tokenize
from hel.core.harness import Harness
from hel.core.types import PredictedEffect, Proposal, ScoredRun, Span
from hel.core.util import short_id
from hel.evolution.capability_gap import _observed_pool
from hel.evolution.retrieval_induction import _validate


def group_proposals(
    parent: Harness,
    rows: list[ScoredRun],
    spans: dict[str, list[Span]],
    catalog: list[dict[str, Any]],
    targets: set[str],
    stock: Mapping[str, Sequence[str]],
) -> tuple[dict[str, list[str]], list[Proposal]]:
    """Find specific anchors and cover different missing groups before adding synonyms.

    DEV judgments are used only to build a term table. Prefer a single trigger
    specific to this intent. Repeated family evidence is required for the
    desired group, even when its wording occurs only once.
    """
    _validate(parent, rows, spans, catalog)
    if not targets:
        return {}, []
    if not targets <= {r.task.id for r in rows if not r.score.success}:
        raise ValueError("Unverified retrieval targets")
    titles = {p["id"]: set(tokenize(p["title"])) for p in catalog}
    frequency = Counter(t for words in titles.values() for t in words)
    families: dict[str, set[str]] = defaultdict(set)
    support: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for r in rows:
        for t in tokenize(r.task.query):
            families[t].add(r.task.family_id)
        for group in r.task.relevant_groups:
            support[tuple(sorted(group))].add(r.task.query.strip().casefold())
    choices: dict[str, list[list[str]]] = defaultdict(list)
    traces: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if r.task.id not in targets:
            continue
        pool = _observed_pool(spans[r.task.id])
        tokens = set(tokenize(r.task.query))
        sources = [
            t
            for t in tokens
            if len(families[t]) == 1 and len(t) > 2 and t.isalpha() and not is_dimension(t)
        ]
        if not sources:
            continue
        cue = min(sources, key=lambda t: (frequency[t], -len(t), t))
        for group in r.task.relevant_groups:
            if pool.intersection(group) or len(support[tuple(sorted(group))]) < 2:
                continue
            hits = Counter(
                t
                for i in group
                for t in titles[i]
                if t not in tokens and t.isalpha() and len(t) > 2
            )
            # Reward terms common to the group but uncommon outside it.
            terms = sorted(hits, key=lambda t: (-(hits[t] ** 2) / frequency[t], -hits[t], t))
            if terms:
                choices[cue].append(terms)
                traces[cue].append(r.run.trace_id)

    learned = {}
    for cue, groups in sorted(choices.items()):
        selected = []
        for rank in range(3):
            for terms in groups:
                if rank < len(terms) and terms[rank] not in selected:
                    selected.append(terms[rank])
        learned[cue] = selected[:6]
    if not learned:
        return {}, []
    proposals: list[Proposal] = []
    original = parent.yaml(REWRITE)
    current = parent.yaml(REWRITE)["expansions"]
    if not isinstance(current, dict):
        raise ValueError("Invalid parent table")
    for include_stock in (False, True):
        for width in (2, 4):
            for weight in (0.5, 1.0):
                expansions = {
                    **(stock if include_stock else {}),
                    **current,
                    **{k: v[:width] for k, v in learned.items()},
                }
                raw = yaml.safe_dump(
                    {**original, "expansions": expansions, "expansion_weight": weight},
                    sort_keys=False,
                    default_flow_style=None,
                    width=100,
                )
                if any(p.edits[REWRITE] == raw for p in proposals):
                    continue
                proposals.append(
                    Proposal(
                        proposal_id=short_id("group", parent.sha, raw),
                        base_harness_sha=parent.sha,
                        mechanism="recover-missing-groups",
                        hypothesis="Expand specific intent terms toward omitted catalog groups",
                        evidence_trace_ids=sorted({tid for ids in traces.values() for tid in ids})[
                            :8
                        ],
                        edits={REWRITE: raw},
                        predicted_effect=PredictedEffect(
                            expected_delta_pp=0, target_failure="retrieval_miss"
                        ),
                    )
                )
    return learned, proposals


def prune_regressions(
    parent: Harness,
    proposal: Proposal,
    before: list[ScoredRun],
    after: list[ScoredRun],
    evidence: dict[str, list[Span]],
) -> tuple[list[str], Proposal | None]:
    """Retract new triggers active on a DEV coverage loss, then require a fresh trial."""
    if proposal.base_harness_sha != parent.sha or set(proposal.edits) != {REWRITE}:
        raise ValueError("Invalid rewrite parent")
    policy = yaml.safe_load(proposal.edits[REWRITE])
    table = policy["expansions"]
    existing = parent.yaml(REWRITE)["expansions"]
    if not isinstance(existing, dict):
        raise ValueError("Invalid expansion table")
    blocked = set()
    for a, b in zip(before, after, strict=True):
        if (
            a.task != b.task
            or a.task.split != "dev"
            or a.run.harness_sha != parent.sha
            or a.run.output is None
            or b.run.output is None
            or a.run.mode != "offline"
            or b.run.mode != "offline"
        ):
            raise ValueError("Unaligned DEV pair")
        old, new = set(a.run.output.results), set(b.run.output.results)
        if (
            (old and not new)
            or (new - old).intersection(a.task.forbidden)
            or any(old.intersection(g) and not new.intersection(g) for g in a.task.relevant_groups)
        ):
            for span in evidence[a.task.id]:
                if span.trace_id != b.run.trace_id or span.harness_sha != b.run.harness_sha:
                    raise ValueError("Mismatched candidate trace")
                if span.operation == "query.rewrite" and isinstance(span.input, dict):
                    blocked.update(
                        set(span.input.get("tokens", [])).intersection(set(table) - set(existing))
                    )
    if not blocked:
        return [], None
    policy["expansions"] = {k: v for k, v in table.items() if k not in blocked}
    if policy["expansions"] == existing:
        return sorted(blocked), None
    edit = yaml.safe_dump(policy, sort_keys=False, default_flow_style=None, width=100)
    retry = proposal.model_copy(
        update=dict(
            proposal_id=short_id("pruned", parent.sha, edit),
            mechanism="pruned-retrieval",
            edits={REWRITE: edit},
        )
    )
    return sorted(blocked), retry
