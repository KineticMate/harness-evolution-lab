"""Provider-independent, offline P10.1 model cards and frozen comparison plans."""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from math import isfinite

from hel.core.util import canonical_json, sha256_text


@dataclass(frozen=True)
class ModelCard:
    """The comparable capabilities and prices for one provider model.

    ``synthetic_fields`` makes an offline assumption visible.  A study may plan
    with a synthetic value, but its report must not present that value as a
    provider receipt.
    """

    provider: str
    model_id: str
    effort: str
    context_limit: int
    supports_tools: bool
    input_usd_per_million: float | None
    output_usd_per_million: float | None
    cache_terms: str
    pricing_date: str
    synthetic_fields: tuple[str, ...] = ()

    def validate(self) -> None:
        if type(self.supports_tools) is not bool:
            raise ValueError("Tool support must be boolean")
        if not self.provider or not self.model_id or not self.effort:
            raise ValueError("Model card requires provider, model ID and effort")
        if (
            not isinstance(self.context_limit, int)
            or isinstance(self.context_limit, bool)
            or self.context_limit < 1
        ):
            raise ValueError("Model card context limit must be positive")
        if self.input_usd_per_million is None or self.output_usd_per_million is None:
            raise ValueError("Model card price is missing")
        if not _finite_number(self.input_usd_per_million) or not _finite_number(
            self.output_usd_per_million
        ):
            raise ValueError("Model card price must be finite")
        if self.input_usd_per_million < 0 or self.output_usd_per_million < 0:
            raise ValueError("Model card price cannot be negative")
        if not self.cache_terms or not self.pricing_date:
            raise ValueError("Model card requires cache terms and pricing date")


@dataclass(frozen=True)
class HarnessSpec:
    """Frozen harness identity; its prompt revision prevents prompt confounding."""

    harness: str
    prompt_revision: str
    requires_tools: bool = False


@dataclass(frozen=True)
class MatrixCell:
    model_id: str
    harness: str


@dataclass(frozen=True)
class ExecutionCell:
    model_id: str
    harness: str
    family: str
    repeat: int


@dataclass(frozen=True)
class ExecutionBlock:
    """A randomized, paired model block for one family/repeat/harness."""

    block_id: int
    cells: tuple[ExecutionCell, ...]


@dataclass(frozen=True)
class FrozenMatrix:
    cards: tuple[ModelCard, ...]
    harnesses: tuple[HarnessSpec, ...]
    families: tuple[str, ...]
    repeats: int
    seed: int
    cells: tuple[MatrixCell, ...]
    blocks: tuple[ExecutionBlock, ...]
    protocol_sha: str

    def to_dict(self) -> dict[str, object]:
        """JSON-safe protocol payload, suitable for hashing or archival."""
        return {
            "schema_version": 1,
            "offline_only": True,
            "cards": [asdict(card) for card in self.cards],
            "harnesses": [asdict(harness) for harness in self.harnesses],
            "families": list(self.families),
            "repeats": self.repeats,
            "seed": self.seed,
            "cells": [asdict(cell) for cell in self.cells],
            "blocks": [asdict(block) for block in self.blocks],
            "paired_noise_control": "same family, repeat and harness within each block",
            "model_only_rule": "all compared harnesses use the same prompt revision",
        }


def archived_model_cards() -> tuple[ModelCard, ModelCard]:
    """Return the supplied archived rates, never querying a provider.

    Context, tools and cache terms were not supplied with the archive.  They
    are deliberately conservative synthetic planning parameters, labelled so a
    later receipt/model-card import can replace them before a live study.
    """
    return (
        ModelCard(
            provider="anthropic",
            model_id="claude-haiku-5-5",
            effort="synthetic-standard",
            context_limit=200_000,
            supports_tools=True,
            input_usd_per_million=0.1,
            output_usd_per_million=0.5,
            cache_terms="synthetic: cache disabled; cache reads and writes are excluded",
            pricing_date="2026-12-16",
            synthetic_fields=("effort", "context_limit", "supports_tools", "cache_terms"),
        ),
        ModelCard(
            provider="anthropic",
            model_id="claude-sonnet-5-5",
            effort="synthetic-standard",
            context_limit=200_000,
            supports_tools=True,
            input_usd_per_million=2.0,
            output_usd_per_million=10.0,
            cache_terms="synthetic: cache disabled; cache reads and writes are excluded",
            pricing_date="2026-12-16",
            synthetic_fields=("effort", "context_limit", "supports_tools", "cache_terms"),
        ),
    )


def freeze_matrix(
    cards: tuple[ModelCard, ...],
    harnesses: tuple[HarnessSpec, ...],
    families: tuple[str, ...],
    *,
    repeats: int,
    seed: int,
) -> FrozenMatrix:
    """Freeze an offline 2 by 2 model × harness study with paired blocks."""
    _validate_inputs(cards, harnesses, families, repeats)
    cells = tuple(
        MatrixCell(card.model_id, harness.harness) for card in cards for harness in harnesses
    )
    rng = random.Random(seed)
    blocks = []
    for index, (harness, family, repeat) in enumerate(
        (harness, family, repeat)
        for repeat in range(repeats)
        for family in families
        for harness in harnesses
    ):
        paired = [ExecutionCell(card.model_id, harness.harness, family, repeat) for card in cards]
        rng.shuffle(paired)
        blocks.append(ExecutionBlock(index, tuple(paired)))
    rng.shuffle(blocks)
    provisional = FrozenMatrix(cards, harnesses, families, repeats, seed, cells, tuple(blocks), "")
    digest = sha256_text(canonical_json(provisional.to_dict()))
    return FrozenMatrix(cards, harnesses, families, repeats, seed, cells, tuple(blocks), digest)


def _validate_inputs(
    cards: tuple[ModelCard, ...],
    harnesses: tuple[HarnessSpec, ...],
    families: tuple[str, ...],
    repeats: int,
) -> None:
    if len(cards) != 2 or len(harnesses) != 2:
        raise ValueError("Frozen P10 matrix requires exactly two models and two harnesses")
    if not families or len(set(families)) != len(families) or any(not item for item in families):
        raise ValueError("Task families must be non-empty and unique")
    if type(repeats) is not int or repeats < 1:
        raise ValueError("Repeats must be positive")
    if len({card.model_id for card in cards}) != len(cards):
        raise ValueError("Model IDs must be unique")
    if any(not h.harness or type(h.requires_tools) is not bool for h in harnesses):
        raise ValueError("Invalid harness name or tool requirement")
    if len({harness.harness for harness in harnesses}) != len(harnesses):
        raise ValueError("Harness names must be unique")
    revisions = {harness.prompt_revision for harness in harnesses}
    if len(revisions) != 1 or "" in revisions:
        raise ValueError("Model-only matrix requires one non-empty prompt revision")
    for card in cards:
        card.validate()
    if any(harness.requires_tools for harness in harnesses) and not all(
        card.supports_tools for card in cards
    ):
        raise ValueError("Model card lacks required tool support")


def validate_completed_cells(matrix: FrozenMatrix, completed: tuple[MatrixCell, ...]) -> None:
    """Reject receipts that omit, duplicate, or add a planned model × harness cell."""
    expected = {(cell.model_id, cell.harness) for cell in matrix.cells}
    actual = [(cell.model_id, cell.harness) for cell in completed]
    if len(actual) != len(set(actual)):
        raise ValueError("Completed evidence has duplicate matrix cells")
    if set(actual) != expected:
        missing = sorted(expected - set(actual))
        extra = sorted(set(actual) - expected)
        raise ValueError(
            f"Completed evidence does not match frozen matrix; missing={missing}, extra={extra}"
        )


def validate_completed_runs(matrix: FrozenMatrix, completed: tuple[ExecutionCell, ...]) -> None:
    """Require evidence for every frozen model, harness, family and repeat cell."""
    expected = {
        (cell.model_id, cell.harness, cell.family, cell.repeat)
        for block in matrix.blocks
        for cell in block.cells
    }
    actual = [(cell.model_id, cell.harness, cell.family, cell.repeat) for cell in completed]
    if len(actual) != len(set(actual)):
        raise ValueError("Completed evidence has duplicate execution cells")
    if set(actual) != expected:
        missing = sorted(expected - set(actual))
        extra = sorted(set(actual) - expected)
        raise ValueError(
            f"Completed runs do not match frozen matrix; missing={missing}, extra={extra}"
        )


def _finite_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)
