"""DEV-only, scope-isolated experience memory for evolution proposers."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from hel.control.policy import GatePolicy
from hel.core.adapter import get_adapter
from hel.core.harness import Harness
from hel.core.types import Attempt
from hel.core.util import (
    artifact_root,
    canonical_json,
    read_json,
    sha256_text,
    write_jsonl,
)
from hel.evaluation.datasets import Dataset

SCHEMA_VERSION = 2


@dataclass(frozen=True)
class ExperienceScope:
    """Everything which can change the meaning of an observed DEV result."""

    adapter: str
    dataset_id: str
    dataset_version: str
    dev_checksum: str
    selection_checksum: str
    scoring_profile: str
    allowed_mutations: tuple[str, ...]
    schema_version: int
    gate: dict[str, Any]
    screening: dict[str, Any]
    candidate_count: int
    proposer_name: str
    fixture_sha: str
    repeats: int
    recipe: dict[str, Any] | None = None

    @classmethod
    def from_run(
        cls,
        harness: Harness,
        dev: Dataset,
        selection: Dataset,
        gate: GatePolicy,
        screening: dict[str, Any],
        candidate_count: int,
        proposer_name: str,
        recipe: dict[str, Any] | None = None,
    ) -> ExperienceScope:
        if dev.split != "dev" or selection.split != "selection":
            raise ValueError("Experience memory requires DEV and SELECTION datasets")
        if candidate_count < 1:
            raise ValueError("Experience memory requires a positive candidate count")
        manifest = harness.manifest
        adapter = get_adapter(manifest.adapter)
        return cls(
            adapter=manifest.adapter,
            dataset_id=dev.dataset_id,
            dataset_version=dev.version,
            dev_checksum=dev.checksum,
            selection_checksum=selection.checksum,
            scoring_profile=manifest.scoring_profile,
            allowed_mutations=tuple(sorted(manifest.allowed_mutations)),
            schema_version=manifest.schema_version,
            gate=gate.model_dump(),
            screening=screening,
            candidate_count=candidate_count,
            proposer_name=proposer_name,
            fixture_sha=adapter.fixture_sha(dev.fixture_dir),
            repeats=adapter.repeats,
            recipe=recipe,
        )

    @property
    def key(self) -> str:
        data = asdict(self)
        # Preserve compatibility with scopes recorded before recipes existed.
        if data["recipe"] is None:
            del data["recipe"]
        return sha256_text(canonical_json(data))

    def describe(self) -> dict[str, Any]:
        # ``config.json`` is JSON. Its read-back representation must compare equal.
        data = asdict(self)
        if data["recipe"] is None:
            del data["recipe"]
        return {"key": self.key, **data, "allowed_mutations": list(self.allowed_mutations)}


@dataclass(frozen=True)
class ExperienceEntry:
    """One safe learning record. Selection and sealed data are structurally absent."""

    schema_version: int
    scope_key: str
    source_round_id: str
    proposal_id: str
    base_harness_sha: str
    mechanism: str
    hypothesis: str
    diff: str
    predicted_delta_pp: float
    dev_delta_pp: float | None
    dev_cost_multiplier: float | None
    dev_cost_profile: dict[str, float]
    dev_delta_by_category_pp: dict[str, float]
    dev_regressions: list[dict[str, Any]]
    dev_objective_gain: float | None
    dev_violations: list[str]

    @property
    def evidence_id(self) -> str:
        # Cached runs can produce identical evidence in several distinct rounds.
        data = asdict(self)
        del data["source_round_id"]
        return sha256_text(canonical_json(data))

    @classmethod
    def from_attempt(
        cls, scope: ExperienceScope, source_round_id: str, attempt: Attempt
    ) -> ExperienceEntry:
        return cls(
            SCHEMA_VERSION,
            scope.key,
            source_round_id,
            attempt.proposal_id,
            attempt.base_harness_sha,
            attempt.mechanism,
            attempt.hypothesis,
            attempt.diff,
            attempt.predicted_delta_pp,
            attempt.dev_delta_pp,
            attempt.dev_cost_multiplier,
            attempt.dev_cost_profile,
            attempt.dev_delta_by_category_pp,
            attempt.dev_regressions,
            attempt.dev_objective_gain,
            attempt.dev_violations,
        )

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> ExperienceEntry:
        if set(row) != set(cls.__dataclass_fields__):
            raise ValueError("experience entry has an unexpected schema")
        return _ENTRY.validate_python(row)

    def to_attempt(self, gate: GatePolicy) -> Attempt:
        if self.dev_delta_pp is None:
            outcome = "not measured on DEV"
        else:
            limit = gate.selection.max_category_regression_pp
            names = sorted(
                name for name, delta in self.dev_delta_by_category_pp.items() if delta < -limit
            )
            if self.dev_violations:
                outcome = "DEV rejected. " + ", ".join(self.dev_violations)
            elif gate.selection.objective != "quality":
                outcome = f"DEV {gate.selection.objective} gain {self.dev_objective_gain}"
            elif names:
                outcome = "DEV category regression: " + ", ".join(names)
            elif self.dev_delta_pp <= 0:
                outcome = f"DEV did not improve ({self.dev_delta_pp:+.2f} pp)"
            else:
                outcome = f"DEV improved ({self.dev_delta_pp:+.2f} pp)"
        return Attempt(
            proposal_id=self.proposal_id,
            base_harness_sha=self.base_harness_sha,
            mechanism=self.mechanism,
            hypothesis=self.hypothesis,
            diff=self.diff,
            predicted_delta_pp=self.predicted_delta_pp,
            outcome=outcome,
            dev_delta_pp=self.dev_delta_pp,
            dev_cost_multiplier=self.dev_cost_multiplier,
            dev_cost_profile=self.dev_cost_profile,
            dev_delta_by_category_pp=self.dev_delta_by_category_pp,
            dev_regressions=self.dev_regressions,
            dev_violations=self.dev_violations,
            dev_objective_gain=self.dev_objective_gain,
        )


_ENTRY = TypeAdapter(ExperienceEntry)


@dataclass(frozen=True)
class ExperienceLoad:
    attempts: list[Attempt]
    audit: dict[str, Any]


def _path(scope: ExperienceScope) -> Path:
    return artifact_root() / "experience" / f"{scope.key}.jsonl"


def _read_rows(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Read append-only JSONL without letting one damaged line hide history."""
    rows: list[dict[str, Any]] = []
    malformed = 0
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if not isinstance(row, dict):
            malformed += 1
            continue
        rows.append(row)
    return rows, malformed


def record_experience(scope: ExperienceScope, source_round_id: str, attempts: list[Attempt]) -> int:
    """Persist only attempts with a measured DEV delta, exactly once."""
    path = _path(scope)
    previous, _ = _read_rows(path) if path.is_file() else ([], 0)
    known = {
        (row.get("source_round_id"), row.get("proposal_id"))
        for row in previous
        if isinstance(row.get("source_round_id"), str) and isinstance(row.get("proposal_id"), str)
    }
    fresh = [
        ExperienceEntry.from_attempt(scope, source_round_id, attempt)
        for attempt in attempts
        if attempt.dev_delta_pp is not None and (source_round_id, attempt.proposal_id) not in known
    ]
    if fresh:
        write_jsonl(path, [*previous, *(asdict(item) for item in fresh)])
    return len(fresh)


def load_experience(
    scope: ExperienceScope, base_harness_sha: str, gate: GatePolicy
) -> ExperienceLoad:
    """Return compatible records for one champion and a compact exclusion audit."""
    path = _path(scope)
    audit: dict[str, Any] = {
        "scope": scope.describe(),
        "path": str(path),
        "accepted": 0,
        "excluded": {"malformed": 0, "scope": 0, "base_harness": 0, "duplicate": 0},
    }
    if not path.is_file():
        return ExperienceLoad([], audit)
    rows, malformed = _read_rows(path)
    audit["excluded"]["malformed"] += malformed
    attempts: list[Attempt] = []
    seen: set[str] = set()
    for row in rows:
        try:
            entry = ExperienceEntry.from_dict(row)
        except (TypeError, ValueError):
            audit["excluded"]["malformed"] += 1
            continue
        if entry.schema_version != SCHEMA_VERSION or entry.scope_key != scope.key:
            audit["excluded"]["scope"] += 1
            continue
        if entry.base_harness_sha != base_harness_sha:
            audit["excluded"]["base_harness"] += 1
            continue
        evidence_id = entry.evidence_id
        if evidence_id in seen:
            audit["excluded"]["duplicate"] += 1
            continue
        seen.add(evidence_id)
        attempts.append(entry.to_attempt(gate))
    audit["accepted"] = len(attempts)
    return ExperienceLoad(attempts, audit)


def import_compatible_rounds(scope: ExperienceScope) -> dict[str, int]:
    """Import only rounds carrying an identical persisted scope declaration."""
    summary = {"imported": 0, "missing_scope": 0, "mismatched_scope": 0, "malformed": 0}
    for attempts_path in sorted((artifact_root() / "rounds").glob("*/attempts.json")):
        config_path = attempts_path.parent / "config.json"
        try:
            config = read_json(config_path)
            if not isinstance(config, dict):
                raise ValueError("Invalid round configuration")
            declared = config.get("experience_scope")
            if declared is None:
                summary["missing_scope"] += 1
                continue
            if declared != scope.describe():
                summary["mismatched_scope"] += 1
                continue
            attempts = [Attempt.model_validate(row) for row in read_json(attempts_path)]
        except (OSError, TypeError, ValueError):
            summary["malformed"] += 1
            continue
        summary["imported"] += record_experience(scope, attempts_path.parent.name, attempts)
    return summary
