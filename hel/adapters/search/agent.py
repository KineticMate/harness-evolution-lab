"""Deterministic search agent whose behaviour is fully driven by harness policies.

Pipeline: constraint extraction -> routing -> query rewrite -> catalog_search ->
constraint filter -> fallback -> diversification -> top-k. Every stage is a span.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hel.adapters.search import diagnostics
from hel.adapters.search.contextual import allow_expansion
from hel.adapters.search.execution import merge_results, plan_queries
from hel.adapters.search.index import fixture_sha, make_tools
from hel.adapters.search.intent_rank import rank_intents
from hel.adapters.search.policies import SearchPolicies, SpanRule, load_policies
from hel.adapters.search.protected_merge import protected_merge
from hel.adapters.search.text import is_dimension, raw_tokens, stem, tokenize
from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.twin.world import World


def apply_rule(query: str, rule: SpanRule) -> tuple[str, list[str]] | None:
    """Split at a learned infix. Consume a bounded clause and match its content."""
    text = query.lower()
    alternatives = "|".join(re.escape(m) for m in sorted(rule.markers, key=len, reverse=True))
    hit = re.search(rf"\b(?:{alternatives})\b", text)
    if hit is None:
        return None
    left = text[: hit.start()].strip(" ,;:")
    right = text[hit.end() :].strip(" ,;:")
    positive = set(tokenize(left))
    tail = tokenize(right)
    # Do not silently drop a long continuation or a second clause.
    if not positive or not tail or len(tail) > 8 or re.search(r"[,;:!?]", right.rstrip("!?")):
        return None
    denied = [t for t in tail if not rule.protect_shared or t not in positive]
    if not denied:
        return None
    return left, sorted(set(denied[: rule.width]))


def extract_constraints(query: str, policies: SearchPolicies) -> tuple[str, list[str]]:
    """Return (query without the negated phrases, excluded stems)."""
    cfg = policies.constraints
    if cfg.span_rule is not None and cfg.span_rule.phase == "query":
        parsed = apply_rule(query, cfg.span_rule)
        if parsed is not None:
            query, extra = parsed
            # Preserve established handling of any earlier constraints.
            legacy = cfg.model_copy(update={"span_rule": None})
            positive, earlier = extract_constraints(
                query, policies.model_copy(update={"constraints": legacy})
            )
            return positive, sorted(set(extra).union(earlier))
    excluded: list[str] = []
    remaining = query.lower()
    if cfg.negation_cues:
        cue = "|".join(re.escape(c) for c in cfg.negation_cues)
        for match in re.finditer(rf"\b(?:{cue})\s+([a-z0-9]+)", remaining):
            excluded.append(stem(match.group(1)))
        remaining = re.sub(rf"\b(?:{cue})\s+[a-z0-9]+", " ", remaining)
    if cfg.suffix_cues:
        cue = "|".join(re.escape(c) for c in cfg.suffix_cues)
        for match in re.finditer(rf"\b([a-z0-9]+)[\s-](?:{cue})\b", remaining):
            excluded.append(stem(match.group(1)))
        remaining = re.sub(rf"\b[a-z0-9]+[\s-](?:{cue})\b", " ", remaining)
    return remaining, sorted(set(excluded))


def classify_route(query: str, tokens: list[str], policies: SearchPolicies) -> tuple[str, str]:
    routing = policies.routing
    raw = set(raw_tokens(query))
    attribute_terms = {stem(t) for t in routing.attribute_terms}
    facts = {
        "has_dimension": any(is_dimension(t) for t in tokens),
        "has_attribute": any(t in attribute_terms for t in tokens),
        "has_generic_cue": any(c in raw for c in routing.generic_cues),
        "always": True,
    }
    for rule in routing.rules:
        if facts[rule.when]:
            return rule.route, rule.when
    return routing.default_route, "default"


def expand_terms(
    tokens: list[str], policies: SearchPolicies, *, query: str = ""
) -> tuple[list[tuple[str, float]], list[str]]:
    rewrite = policies.rewrite
    terms: list[tuple[str, float]] = [(t, 1.0) for t in dict.fromkeys(tokens)]
    present = {t for t, _ in terms}
    added: list[str] = []
    table = {stem(k): v for k, v in rewrite.expansions.items()}
    for token in tokens:
        extras = table.get(token, [])
        if extras and not allow_expansion(query, tokens, token, extras, rewrite.context_mode):
            continue
        for extra in extras:
            for piece in tokenize(extra):
                if piece not in present and len(added) < rewrite.max_expansion_terms:
                    present.add(piece)
                    added.append(piece)
                    terms.append((piece, rewrite.expansion_weight))
    return terms, added


def _search(
    gateway: ToolGateway,
    terms: list[tuple[str, float]],
    policies: SearchPolicies,
    *,
    planning: str | None = None,
) -> dict[str, Any]:
    retrieval = policies.retrieval
    extra = {}
    if planning and retrieval.execution:
        extra = {"segment_query": planning, "part_limit": retrieval.execution.part_limit}
    return gateway.call(
        "catalog_search",
        {
            **extra,
            "terms": [[t, w] for t, w in terms],
            "field_weights": dict(retrieval.field_weights),
            "k1": retrieval.k1,
            "b": retrieval.b,
            "pool": retrieval.candidate_pool,
        },
    )


def _violates(item: dict[str, Any], excluded: list[str], fields: list[str]) -> bool:
    haystack = set(tokenize(" ".join(str(item.get(f, "")) for f in fields)))
    return any(term in haystack for term in excluded)


def refine_results(
    items: list[dict[str, Any]], positive: str, denied: list[str], fields: list[str], rule: SpanRule
) -> list[dict[str, Any]]:
    """Rank evidence for the positive clause before removing negative matches.

    A result can contain both the requested item and tokens from an alternative.
    Only compare fields already returned by the tool. No query labels or IDs
    participate in the decision, and surviving results keep their original order.
    """
    retained = [not _violates(item, denied, fields) for item in items]
    if rule.protect_intent != "off" and not all(retained):
        wanted = set(tokenize(positive))
        scores = []
        for item in items:
            text = " ".join(str(item.get(f, "")) for f in fields)
            tokens = set(tokenize(text))
            strength = sum(2 if is_dimension(t) else 1 for t in wanted & tokens)
            scores.append((strength, -len(tokens.intersection(denied))))
        best = max(scores)
        if best[0]:
            for i, score in enumerate(scores):
                if score == best:
                    retained[i] = True
                    if rule.protect_intent == "best":
                        break
        if not any(retained):
            return items
    return [item for item, keep in zip(items, retained, strict=True) if keep]


def _diversify(items: list[dict[str, Any]], max_per_category: int) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    head: list[dict[str, Any]] = []
    tail: list[dict[str, Any]] = []
    for item in items:
        seen = counts.get(item["category"], 0)
        if seen < max_per_category:
            counts[item["category"]] = seen + 1
            head.append(item)
        else:
            tail.append(item)
    return head + tail


class SearchAdapter:
    agent_id = "search"
    stateful = False
    deterministic = True
    repeats = 1
    max_workers = 1

    def validate(self, harness: Harness) -> list[str]:
        try:
            load_policies(harness)
        except Exception as exc:
            return [str(exc)]
        return []

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        return make_tools(fixture_dir)

    def fixture_sha(self, fixture_dir: Path) -> str:
        return fixture_sha(fixture_dir)

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        policies = load_policies(harness)
        execution = policies.retrieval.execution
        if execution is not None:
            plan = plan_queries(task.query, execution)
            if execution.needs_original and (len(plan) > 1 or execution.split == "catalog"):
                infer = execution.split == "catalog" and len(plan) <= 1
                original, top, cuts = self._single(task, policies, gateway, recorder, True, infer)
                if infer:
                    plan = cuts
                if len(plan) <= 1 or len(plan) > execution.part_limit:
                    return original
                return self._run_execution(task, policies, gateway, recorder, plan, top)
            if len(plan) > 1:
                return self._run_execution(task, policies, gateway, recorder, plan)
        return self._single(task, policies, gateway, recorder)[0]

    def _single(
        self,
        task: TaskInput,
        policies: SearchPolicies,
        gateway: ToolGateway,
        recorder: TraceRecorder,
        reserved: bool = False,
        infer: bool = False,
    ) -> tuple[AgentOutput, list[dict[str, Any]], list[str]]:
        with recorder.span("agent.run", input={"query": task.query}) as root:
            query = task.query
            excluded: list[str] = []
            if policies.constraints.negation_handling != "off":
                with recorder.span("constraint.extract", input={"query": query}) as span:
                    query, excluded = extract_constraints(query, policies)
                    span.output = {"query": query, "excluded": excluded}

            tokens = tokenize(query)
            with recorder.span("route.classify", input={"tokens": tokens}) as span:
                route_name, matched = classify_route(task.query, tokens, policies)
                span.output = {"route": route_name, "matched_rule": matched}
            route = policies.routing.routes[route_name]

            with recorder.span("query.rewrite", input={"tokens": tokens}) as span:
                if route.expand:
                    terms, added = expand_terms(tokens, policies, query=query)
                else:
                    terms, added = [(t, 1.0) for t in dict.fromkeys(tokens)], []
                span.output = {"terms": terms, "added": added}

            response = (
                _search(gateway, terms, policies, planning=query if infer else None)
                if terms
                else {}
            )
            items = response.get("results", [])
            cuts = response.get("segments", [])

            fallback_used = False
            fb = policies.fallback
            weak = len(items) < fb.min_results or (
                bool(items) and items[0]["score"] < fb.min_top_score
            )
            if not reserved and fb.enabled and weak and tokens:
                with recorder.span("fallback", input={"reason": "weak_results"}) as span:
                    forced, _ = expand_terms(tokens, policies, query=query)
                    if forced != terms:
                        fallback_used = True
                        best = {item["id"]: item for item in items}
                        for item in _search(gateway, forced, policies)["results"]:
                            if item["id"] not in best or item["score"] > best[item["id"]]["score"]:
                                best[item["id"]] = item
                        items = sorted(best.values(), key=lambda i: (-i["score"], i["id"]))
                    span.output = {"used": fallback_used, "pool": len(items)}

            if excluded:
                with recorder.span("constraint.filter", input={"excluded": excluded}) as span:
                    before = len(items)
                    fields = [str(f) for f in policies.constraints.match_fields]
                    items = [i for i in items if not _violates(i, excluded, fields)]
                    span.output = {"removed": before - len(items)}

            if route.diversify:
                with recorder.span("rank.diversify", input={"max": route.max_per_category}) as span:
                    items = _diversify(items, route.max_per_category)
                    span.output = {"order": [i["id"] for i in items[: policies.retrieval.top_k]]}

            rule = policies.constraints.span_rule
            refinement = (
                apply_rule(task.query, rule)
                if rule
                and rule.phase == "results"
                and policies.constraints.negation_handling == "filter"
                else None
            )
            intent_mode = policies.retrieval.intent_ranking
            if intent_mode != "off":
                with recorder.span("rank.intents", input={"mode": intent_mode}) as span:
                    positive_query = refinement[0] if refinement else query
                    items = rank_intents(
                        positive_query, items, intent_mode, policies.retrieval.top_k
                    )
                    span.output = {"order": [i["id"] for i in items[: policies.retrieval.top_k]]}
            top = items[: policies.retrieval.top_k]
            if refinement and rule:
                positive, denied = refinement
                fields = list(map(str, policies.constraints.match_fields))
                if rule.protect_shared and len(top) > 1:
                    # Terms present in every result cannot distinguish alternatives.
                    denied = [t for t in denied if not all(_violates(i, [t], fields) for i in top)]
                with recorder.span("constraint.refine", input={"excluded": denied}) as span:
                    initial_size = len(top)
                    top = refine_results(top, positive, denied, fields, rule)
                    span.output = {"removed": initial_size - len(top)}
                    excluded = sorted(set(excluded).union(denied))
            output = AgentOutput(
                results=[i["id"] for i in top],
                metadata={
                    "route": route_name,
                    "excluded": excluded,
                    "expanded_terms": added,
                    "fallback_used": fallback_used,
                    "categories": [i["category"] for i in top],
                },
            )
            root.output = output.model_dump()
            return output, top, cuts

    def _run_execution(
        self,
        task: TaskInput,
        policies: SearchPolicies,
        gateway: ToolGateway,
        recorder: TraceRecorder,
        plan: list[str],
        original: list[dict[str, Any]] | None = None,
    ) -> AgentOutput:
        """Run each planned query through the normal retrieval stages, sans fallback."""
        execution = policies.retrieval.execution
        assert execution is not None
        with recorder.span(
            "execution.plan",
            input={"query": task.query, "split": execution.split, "calls": execution.calls},
        ) as plan_span:
            result_sets: list[list[dict[str, Any]]] = []
            routes: list[str] = []
            expanded: list[str] = []
            for query in plan:
                excluded: list[str] = []
                if policies.constraints.negation_handling != "off":
                    with recorder.span("constraint.extract", input={"query": query}) as span:
                        query, excluded = extract_constraints(query, policies)
                        span.output = {"query": query, "excluded": excluded}
                tokens = tokenize(query)
                with recorder.span("route.classify", input={"tokens": tokens}) as span:
                    route_name, matched = classify_route(query, tokens, policies)
                    span.output = {"route": route_name, "matched_rule": matched}
                routes.append(route_name)
                route = policies.routing.routes[route_name]
                with recorder.span("query.rewrite", input={"tokens": tokens}) as span:
                    if route.expand:
                        terms, added = expand_terms(tokens, policies, query=query)
                    else:
                        terms, added = [(token, 1.0) for token in dict.fromkeys(tokens)], []
                    span.output = {"terms": terms, "added": added}
                expanded.extend(added)
                items = _search(gateway, terms, policies)["results"] if terms else []
                if excluded:
                    with recorder.span("constraint.filter", input={"excluded": excluded}) as span:
                        before = len(items)
                        fields = [str(field) for field in policies.constraints.match_fields]
                        items = [item for item in items if not _violates(item, excluded, fields)]
                        span.output = {"removed": before - len(items)}
                if route.diversify:
                    with recorder.span(
                        "rank.diversify", input={"max": route.max_per_category}
                    ) as span:
                        items = _diversify(items, route.max_per_category)
                        span.output = {
                            "order": [item["id"] for item in items[: policies.retrieval.top_k]]
                        }
                rule = policies.constraints.span_rule
                refinement = (
                    apply_rule(query, rule)
                    if rule
                    and rule.phase == "results"
                    and policies.constraints.negation_handling == "filter"
                    else None
                )
                if policies.retrieval.intent_ranking != "off":
                    with recorder.span(
                        "rank.intents", input={"mode": policies.retrieval.intent_ranking}
                    ) as span:
                        items = rank_intents(
                            refinement[0] if refinement else query,
                            items,
                            policies.retrieval.intent_ranking,
                            policies.retrieval.top_k,
                        )
                        span.output = {
                            "order": [item["id"] for item in items[: policies.retrieval.top_k]]
                        }
                top = items[: policies.retrieval.top_k]
                if refinement and rule:
                    positive, denied = refinement
                    fields = [str(field) for field in policies.constraints.match_fields]
                    if rule.protect_shared and len(top) > 1:
                        denied = [
                            term
                            for term in denied
                            if not all(_violates(item, [term], fields) for item in top)
                        ]
                    with recorder.span("constraint.refine", input={"excluded": denied}) as span:
                        initial_size = len(top)
                        top = refine_results(top, positive, denied, fields, rule)
                        span.output = {"removed": initial_size - len(top)}
                result_sets.append(top)

            if execution.merge in ("protected", "adaptive"):
                prior = original if original and execution.merge == "protected" else []
                merged = protected_merge(plan, result_sets, prior, policies.retrieval.top_k)
            else:
                merged = merge_results(result_sets, execution.merge, policies.retrieval.top_k)
            # A negation may live in a different planned fragment.  Apply the
            # original full-query exclusions once more after merging so splitting
            # never weakens an existing constraint.
            global_excluded: list[str] = []
            if policies.constraints.negation_handling != "off":
                _, global_excluded = extract_constraints(task.query, policies)
            if global_excluded:
                fields = [str(field) for field in policies.constraints.match_fields]
                merged = [item for item in merged if not _violates(item, global_excluded, fields)]
            output = AgentOutput(
                results=[item["id"] for item in merged],
                metadata={
                    "route": routes[0],
                    "excluded": global_excluded,
                    "expanded_terms": list(dict.fromkeys(expanded)),
                    "fallback_used": False,
                    "categories": [item["category"] for item in merged],
                },
            )
            plan_span.output = {
                "queries": plan,
                "merge": execution.merge,
                "original_top": [item["id"] for item in original or []],
                "results": output.results,
            }
            return output

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        return diagnostics.diagnose(scored, spans, fixture_dir)

    def artifact_hints(self) -> dict[str, list[str]]:
        return diagnostics.ARTIFACT_HINTS
