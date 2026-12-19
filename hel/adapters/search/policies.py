"""Typed schema for the search harness policy files (the editable surface)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from hel.core.harness import Harness

Predicate = Literal["has_dimension", "has_attribute", "has_generic_cue", "always"]

REWRITE = "policies/query-rewrite.yaml"
ROUTING = "policies/tool-routing.yaml"
CONSTRAINTS = "policies/constraints.yaml"
RETRIEVAL = "policies/retrieval.yaml"
FALLBACK = "policies/fallback.yaml"


class _Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RewritePolicy(_Policy):
    context_mode: Literal["always", "focused", "sparse"] = "always"
    expansions: dict[str, list[str]] = Field(default_factory=dict)
    expansion_weight: float = Field(0.5, ge=0.0, le=1.0)
    max_expansion_terms: int = Field(8, ge=0, le=16)


class Route(_Policy):
    expand: bool = False
    diversify: bool = False
    max_per_category: int = Field(2, ge=1, le=5)


class RoutingRule(_Policy):
    when: Predicate
    route: str


class RoutingPolicy(_Policy):
    default_route: str
    rules: list[RoutingRule] = Field(default_factory=list)
    routes: dict[str, Route]
    attribute_terms: list[str] = Field(default_factory=list)
    generic_cues: list[str] = Field(default_factory=list)


Marker = Annotated[
    str, StringConstraints(pattern=r"^[a-z]{1,24}( [a-z]{1,24}){0,2}$", max_length=74)
]


class SpanRule(_Policy):
    markers: list[Marker] = Field(min_length=1, max_length=8)
    phase: Literal["query", "results"]
    width: int = Field(strict=True, ge=1, le=8)
    protect_shared: bool = Field(strict=True)
    protect_intent: Literal["off", "best", "ties"] = "off"


class ConstraintPolicy(_Policy):
    span_rule: SpanRule | None = None
    negation_handling: Literal["off", "filter"] = "off"
    negation_cues: list[str] = Field(default_factory=lambda: ["without", "no", "not", "non"])
    suffix_cues: list[str] = Field(default_factory=lambda: ["free"])
    match_fields: list[Literal["material", "title"]] = ["material", "title"]


class ExecutionPolicy(_Policy):
    split: Literal["clauses", "punctuation", "windows", "intent", "catalog"]
    calls: int = Field(strict=True, ge=2, le=4)
    merge: Literal["round_robin", "score", "rrf", "protected", "adaptive"]

    @property
    def needs_original(self) -> bool:
        return self.merge == "protected" or self.split == "catalog"

    @property
    def part_limit(self) -> int:
        return self.calls - int(self.needs_original)


class RetrievalPolicy(_Policy):
    intent_ranking: Literal["off", "coverage"] = "off"
    k1: float = Field(1.2, ge=0.1, le=3.0)
    b: float = Field(0.75, ge=0.0, le=1.0)
    field_weights: dict[Literal["title", "category", "description", "attributes"], float]
    candidate_pool: int = Field(20, ge=5, le=50)
    top_k: int = Field(5, ge=1, le=5)  # the product surface shows five results
    execution: ExecutionPolicy | None = None


class FallbackPolicy(_Policy):
    enabled: bool = False
    min_results: int = Field(5, ge=0, le=20)
    min_top_score: float = Field(0.0, ge=0.0)
    strategy: Literal["force_expand"] = "force_expand"


class SearchPolicies(_Policy):
    rewrite: RewritePolicy
    routing: RoutingPolicy
    constraints: ConstraintPolicy
    retrieval: RetrievalPolicy
    fallback: FallbackPolicy


def load_policies(harness: Harness) -> SearchPolicies:
    policies = SearchPolicies(
        rewrite=RewritePolicy.model_validate(harness.yaml(REWRITE)),
        routing=RoutingPolicy.model_validate(harness.yaml(ROUTING)),
        constraints=ConstraintPolicy.model_validate(harness.yaml(CONSTRAINTS)),
        retrieval=RetrievalPolicy.model_validate(harness.yaml(RETRIEVAL)),
        fallback=FallbackPolicy.model_validate(harness.yaml(FALLBACK)),
    )
    routing = policies.routing
    if routing.default_route not in routing.routes:
        raise ValueError(f"default_route {routing.default_route!r} is not defined in routes")
    for rule in routing.rules:
        if rule.route not in routing.routes:
            raise ValueError(f"routing rule targets unknown route {rule.route!r}")
    return policies
