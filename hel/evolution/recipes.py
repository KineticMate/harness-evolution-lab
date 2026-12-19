"""Trusted, versioned compositions of an evolution proposer and search policy.

Recipes are data declared in this module.  They never import Python code named by a
configuration file, and every recipe still goes through the normal patch, evaluation,
spend and release controls.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from hel.core.adapter import get_adapter
from hel.evolution.operators import OperatorPlan
from hel.evolution.proposer import Proposer
from hel.evolution.screening import Screening


@dataclass(frozen=True)
class Recipe:
    """A named, immutable choice of proposer and DEV screening policy."""

    name: str
    version: int
    proposer: str
    screening: Screening
    description: str
    requires_budget: bool = False
    operators: OperatorPlan = field(default_factory=OperatorPlan)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9-]*", self.name) or self.version < 1:
            raise ValueError("Invalid recipe name or version")

    def validate(self, adapter: str, budget_usd: float | None) -> None:
        # ``dataclasses.replace`` and deserialisers can bypass the constructor's
        # annotation at runtime.  Fail before an evolution artifact is created.
        if not isinstance(self.operators, OperatorPlan):
            raise ValueError("Invalid operator plan")
        if self.requires_budget and budget_usd is None:
            raise ValueError(f"recipe {self.identifier} requires --budget-usd")
        if budget_usd is not None and (not math.isfinite(budget_usd) or budget_usd <= 0):
            raise ValueError("--budget-usd must be finite and positive")
        requires_determinism = self.screening.strategy in ("staged", "hybrid", "adaptive")
        if requires_determinism and not get_adapter(adapter).deterministic:
            raise ValueError(
                "Staged, Hybrid and Adaptive screening require a deterministic adapter"
            )

    @property
    def identifier(self) -> str:
        return f"{self.name}-v{self.version}"

    def describe(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "proposer": self.proposer,
            "screening": asdict(self.screening),
            "requires_budget": self.requires_budget,
            "operators": self.operators.describe(),
            "description": self.description,
        }


@dataclass(frozen=True)
class ResolvedRecipe:
    """A recipe bound to the exact proposer instance used by one invocation."""

    recipe: Recipe
    proposer_name: str
    adapter: str

    def checked_settings(
        self, adapter: str, proposer: Proposer, screening: Screening, budget_usd: float | None
    ) -> dict[str, object]:
        if (
            self.adapter != adapter
            or self.proposer_name != proposer.name
            or self.recipe.screening != screening
        ):
            raise ValueError("Resolved recipe does not match the adapter, proposer or screening")
        self.recipe.validate(adapter, budget_usd)
        return self.describe()

    def describe(self) -> dict[str, object]:
        return {
            **self.recipe.describe(),
            "proposer_name": self.proposer_name,
            "adapter": self.adapter,
        }


RECIPES = (
    Recipe(
        "default",
        1,
        "heuristic",
        Screening(),
        "Deterministic full DEV evaluation using the built-in heuristic proposer.",
    ),
    Recipe(
        "staged",
        1,
        "heuristic",
        Screening("staged", keep=2, seed=0),
        "Deterministic staged DEV screening followed by the existing full gates.",
    ),
    Recipe(
        "hybrid",
        1,
        "heuristic",
        Screening("hybrid", keep=2, seed=0),
        "Objective-aware deterministic DEV screening followed by the existing full gates.",
    ),
    Recipe(
        "playbook",
        1,
        "heuristic",
        Screening(),
        "Opt-in deterministic ranking and DEV-only playbook observations.",
        operators=OperatorPlan(rank="proposal-id", critic="dev-playbook"),
    ),
    Recipe(
        "opro",
        1,
        "opro",
        Screening(),
        "Opt-in OPRO-style proposer with full DEV evaluation and the existing gates.",
        requires_budget=True,
    ),
)


def list_recipes() -> tuple[Recipe, ...]:
    return RECIPES


def get_recipe(identifier: str) -> Recipe:
    for recipe in RECIPES:
        if recipe.identifier == identifier:
            return recipe
    known = ", ".join(recipe.identifier for recipe in RECIPES)
    raise ValueError(f"unknown recipe {identifier!r}; known: {known}")


def resolve_recipe(
    identifier: str | Recipe,
    adapter: str,
    factory: Callable[[str, str], Proposer],
    *,
    budget_usd: float | None,
) -> tuple[Proposer, ResolvedRecipe]:
    """Resolve a trusted recipe before any evaluation or provider operation."""

    recipe = get_recipe(identifier) if isinstance(identifier, str) else identifier
    if any(entry.identifier == recipe.identifier and entry != recipe for entry in RECIPES):
        raise ValueError("Custom recipe conflicts with a built-in identifier")
    recipe.validate(adapter, budget_usd)
    proposer = factory(adapter, recipe.proposer)
    return proposer, ResolvedRecipe(recipe, proposer.name, adapter)
