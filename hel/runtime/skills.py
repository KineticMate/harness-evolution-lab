"""Data-only skill packages and deterministic capability-safe selection.

A skill is instruction data.  This module deliberately has no dynamic import,
code loader, or callback field.  The runtime owns all execution capabilities.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from enum import StrEnum

from hel.core.util import canonical_json, sha256_text
from hel.runtime.context import (
    ContextAssembler,
    ContextAssembly,
    ContextBudget,
    ContextBudgetError,
    ContextItem,
)


class SkillContractError(ValueError):
    """A package or selection request is structurally invalid."""


class SelectionStatus(StrEnum):
    SELECTED = "selected"
    ABSTAINED = "abstained"


@dataclass(frozen=True, slots=True)
class SkillManifest:
    """The reviewable metadata for an immutable instruction package."""

    skill_id: str
    version: str
    purpose: str
    triggers: frozenset[str]
    inputs: tuple[str, ...]
    permitted_capabilities: frozenset[str]
    context_requirement: str
    output_contract: str
    tests: tuple[str, ...]
    author: str
    provenance: str
    reviewed: bool
    priority: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.triggers, frozenset):
            raise SkillContractError("skill triggers must be a frozenset")
        if not isinstance(self.inputs, tuple):
            raise SkillContractError("skill inputs must be a tuple")
        if not isinstance(self.permitted_capabilities, frozenset):
            raise SkillContractError("skill capabilities must be a frozenset")
        if not isinstance(self.tests, tuple):
            raise SkillContractError("skill tests must be a tuple")
        for field in (
            "skill_id",
            "version",
            "purpose",
            "context_requirement",
            "output_contract",
            "author",
            "provenance",
        ):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise SkillContractError(f"skill {field} must be a nonempty string")
        if not self.triggers or any(
            not isinstance(value, str) or not value for value in self.triggers
        ):
            raise SkillContractError("skill triggers must be nonempty strings")
        if not self.inputs or any(not isinstance(value, str) or not value for value in self.inputs):
            raise SkillContractError("skill inputs must be nonempty strings")
        if len(set(self.inputs)) != len(self.inputs):
            raise SkillContractError("skill inputs must be unique")
        if not self.tests or any(not isinstance(value, str) or not value for value in self.tests):
            raise SkillContractError("skill tests must be nonempty strings")
        if any(not isinstance(value, str) or not value for value in self.permitted_capabilities):
            raise SkillContractError("skill capabilities must be nonempty strings")
        if type(self.priority) is not int:
            raise SkillContractError("skill priority must be an integer")
        if type(self.reviewed) is not bool:
            raise SkillContractError("skill reviewed must be a boolean")

    @property
    def identity(self) -> str:
        return f"{self.skill_id}@{self.version}"

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["triggers"] = sorted(self.triggers)
        result["permitted_capabilities"] = sorted(self.permitted_capabilities)
        return result


@dataclass(frozen=True, slots=True)
class SkillPackage:
    """A signed-by-digest instruction package that cannot contain executable code."""

    manifest: SkillManifest
    instructions: str

    def __post_init__(self) -> None:
        if not isinstance(self.manifest, SkillManifest):
            raise SkillContractError("skill package needs a SkillManifest")
        if not isinstance(self.instructions, str) or not self.instructions.strip():
            raise SkillContractError("skill instructions must be a nonempty string")

    @property
    def digest(self) -> str:
        return sha256_text(canonical_json(self.to_dict()))

    def to_dict(self) -> dict[str, object]:
        return {"manifest": self.manifest.to_dict(), "instructions": self.instructions}

    def context_item(self) -> ContextItem:
        return ContextItem(
            item_id=f"skill:{self.manifest.identity}",
            content=self.instructions,
            source=f"skill://{self.manifest.identity}?sha256={self.digest}",
            trust="trusted",
            priority=self.manifest.priority,
        )


class SkillRegistry:
    """An immutable-version registry with no package discovery side effects."""

    def __init__(self, packages: Iterable[SkillPackage]) -> None:
        index: dict[tuple[str, str], SkillPackage] = {}
        for package in packages:
            if not isinstance(package, SkillPackage):
                raise SkillContractError("registry contains SkillPackage entries only")
            if not package.manifest.reviewed:
                raise SkillContractError("registry accepts reviewed packages only")
            key = (package.manifest.skill_id, package.manifest.version)
            if key in index:
                raise SkillContractError(f"duplicate skill version {package.manifest.identity}")
            index[key] = package
        self._index = index

    def get(self, skill_id: str, version: str) -> SkillPackage:
        try:
            return self._index[(skill_id, version)]
        except KeyError as error:
            raise SkillContractError(f"unknown skill version {skill_id}@{version}") from error

    def packages(self) -> tuple[SkillPackage, ...]:
        return tuple(sorted(self._index.values(), key=lambda item: item.manifest.identity))

    def manifest(self) -> dict[str, object]:
        packages = [
            {
                "identity": package.manifest.identity,
                "digest": package.digest,
                "manifest": package.manifest.to_dict(),
            }
            for package in self.packages()
        ]
        return {
            "schema": "runtime-skills-v1",
            "packages": packages,
            "sha256": sha256_text(canonical_json(packages)),
        }


@dataclass(frozen=True, slots=True)
class SelectionRequest:
    """The explicit policy boundary for one skill selection."""

    signals: frozenset[str]
    available_capabilities: frozenset[str]
    budget: ContextBudget
    max_skills: int = 3
    required_context: tuple[ContextItem, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.signals, frozenset):
            raise SkillContractError("selection signals must be a frozenset")
        if not isinstance(self.available_capabilities, frozenset):
            raise SkillContractError("selection capabilities must be a frozenset")
        if not self.signals or any(
            not isinstance(value, str) or not value for value in self.signals
        ):
            raise SkillContractError("selection signals must be nonempty strings")
        if any(not isinstance(value, str) or not value for value in self.available_capabilities):
            raise SkillContractError("selection capabilities must be nonempty strings")
        if not isinstance(self.budget, ContextBudget):
            raise SkillContractError("selection needs a ContextBudget")
        if not isinstance(self.required_context, tuple) or any(
            not isinstance(item, ContextItem) for item in self.required_context
        ):
            raise SkillContractError("selection required_context must contain ContextItem values")
        if type(self.max_skills) is not int or self.max_skills < 1:
            raise SkillContractError("selection max_skills must be positive")


@dataclass(frozen=True, slots=True)
class SkillSelection:
    status: SelectionStatus
    packages: tuple[SkillPackage, ...]
    reason: str
    registry_sha256: str
    budget: ContextBudget
    required_context: tuple[ContextItem, ...]

    @property
    def skill_digests(self) -> tuple[str, ...]:
        return tuple(package.digest for package in self.packages)

    def context_items(self) -> tuple[ContextItem, ...]:
        return tuple(package.context_item() for package in self.packages)

    def assemble_context(
        self, required: tuple[ContextItem, ...] | None = None, *, as_of: int | None = None
    ) -> ContextAssembly:
        """Build the P16 window that includes the selected instruction data."""
        actual = self.required_context if required is None else required
        return ContextAssembler(self.budget).assemble((*actual, *self.context_items()), as_of=as_of)

    def manifest(self) -> dict[str, object]:
        """Return trace-safe selected identities and immutable package digests."""
        packages = [
            {"identity": package.manifest.identity, "digest": package.digest}
            for package in self.packages
        ]
        return {
            "schema": "runtime-skill-selection-v1",
            "status": self.status.value,
            "reason": self.reason,
            "registry_sha256": self.registry_sha256,
            "packages": packages,
            "sha256": sha256_text(canonical_json(packages)),
        }


class SkillSelector:
    """Select compatible skills in a stable order or return an explicit abstention."""

    def __init__(self, registry: SkillRegistry) -> None:
        self._registry = registry

    def select(self, request: SelectionRequest) -> SkillSelection:
        candidates = [
            package
            for package in self._registry.packages()
            if package.manifest.triggers.intersection(request.signals)
        ]
        eligible = [
            package
            for package in candidates
            if package.manifest.permitted_capabilities.issubset(request.available_capabilities)
        ]
        if candidates and not eligible:
            return self._result(
                SelectionStatus.ABSTAINED,
                (),
                "capability_denied",
                request.budget,
                request.required_context,
            )
        ordered = sorted(
            eligible,
            key=lambda package: (
                -package.manifest.priority,
                package.manifest.identity,
                package.digest,
            ),
        )
        picked: list[SkillPackage] = []
        contracts: set[str] = set()
        for package in ordered:
            if package.manifest.output_contract in contracts:
                return self._result(
                    SelectionStatus.ABSTAINED,
                    (),
                    "output_contract_conflict",
                    request.budget,
                    request.required_context,
                )
            if len(picked) >= request.max_skills:
                break
            candidate = [*picked, package]
            try:
                items = tuple(item.context_item() for item in candidate)
                ContextAssembler(request.budget).assemble((*request.required_context, *items))
            except ContextBudgetError:
                return self._result(
                    SelectionStatus.ABSTAINED,
                    (),
                    "context_budget_exhausted",
                    request.budget,
                    request.required_context,
                )
            picked.append(package)
            contracts.add(package.manifest.output_contract)
        if not picked:
            return self._result(
                SelectionStatus.ABSTAINED,
                (),
                "no_matching_skill",
                request.budget,
                request.required_context,
            )
        return self._result(
            SelectionStatus.SELECTED,
            tuple(picked),
            "selected",
            request.budget,
            request.required_context,
        )

    def _result(
        self,
        status: SelectionStatus,
        packages: tuple[SkillPackage, ...],
        reason: str,
        budget: ContextBudget,
        required_context: tuple[ContextItem, ...] = (),
    ) -> SkillSelection:
        return SkillSelection(
            status,
            packages,
            reason,
            str(self._registry.manifest()["sha256"]),
            budget,
            required_context,
        )
