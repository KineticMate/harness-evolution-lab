"""Read-only view of the local artifact store for the dashboard.

Nothing here writes to the store, executes an agent or loads a dataset split. Paths
inside the sealed directory are never read, experiments recorded on the sealed split
are skipped, and release records are reduced to the aggregates the release flow stores.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hel.control.release import ReleaseRecord
from hel.core.types import (
    Attempt,
    EvidencePack,
    PairedReport,
    Proposal,
    RunRecord,
    SelectionDecision,
    Span,
)
from hel.core.util import read_json, read_jsonl, short_id
from hel.evaluation.datasets import public_dir, sealed_dir

RUN_ID = re.compile(r"^run_[0-9a-f]{6,64}$")
ARTIFACT_ID = re.compile(r"^[a-z]{2,5}_[0-9a-f]{6,64}$")

# Fields of a sealed holdout report that are aggregates. Anything else (per-task rows,
# the ids of regressed tasks) is dropped even if a record carried it.
HOLDOUT_AGGREGATES = (
    "experiment_id",
    "n_tasks",
    "n_families",
    "n_runs_per_task",
    "success_baseline",
    "success_candidate",
    "delta_pp",
    "ci95_pp",
    "ci_method",
    "recall_baseline",
    "recall_candidate",
    "mrr_baseline",
    "mrr_candidate",
    "cost_multiplier",
    "p95_latency_multiplier",
    "wins",
    "losses",
    "ties",
    "hard_failures",
    "baseline_hard_failures",
    "service_failures",
    "baseline_service_failures",
    "retries",
    "baseline_retries",
    "warnings",
)
SHADOW_FIELDS = (
    "shadow_id",
    "previous_sha",
    "champion_sha",
    "n_requests",
    "status_counts",
    "cost_multiplier",
    "p95_latency_multiplier",
    "rates_judged",
    "breaches",
    "verdict",
)
RELEASE_FIELDS = (
    "release_id",
    "dataset_id",
    "baseline_sha",
    "candidate_sha",
    "passed",
    "reasons",
    "queries_used",
    "queries_budget",
    "status",
    "reviewer",
    "target",
)


class ShadowSummary(BaseModel):
    """Shape check for the shadow-check fields the dashboard formats as numbers or lists."""

    cost_multiplier: float | None = None
    p95_latency_multiplier: float | None = None
    breaches: list[Any] | None = None


class RegistryEvent(BaseModel):
    """Shape check for a registry line; other keys are kept as details."""

    model_config = ConfigDict(extra="allow")
    harness_sha: str
    status: str


def _read_report(path: Path, *, release: bool = False) -> Any:
    """Drop only the historical stratification extension from the display copy."""
    data = read_json(path)
    report = data.get("holdout") if release and isinstance(data, dict) else data
    if isinstance(report, dict) and "per_stratum" in report:
        report.pop("per_stratum")
        rows = report.get("per_task")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    row.pop("stratum", None)
    return data


class RoundConfig(BaseModel):
    """Immutable round settings, deliberately kept separate from its attempt id."""

    model_config = ConfigDict(extra="forbid")
    config_sha: str
    experience_scope: dict[str, Any] | None = None
    config: dict[str, Any]


class ScreeningStage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_ids: list[str]
    net_wins: dict[str, int]
    # Raw paired deltas from the DEV sample.  They are optional for old artifacts
    # produced before objective-aware Hybrid screening existed.
    objective_scores: dict[str, dict[str, float]] = Field(default_factory=dict)
    kept: list[str]
    # Adaptive screening records why it could or could not separate a DEV tie.
    # These remain optional so historical artifacts keep their original shape.
    failed_tasks: int | None = None
    control_tasks: int | None = None
    families: int | None = None
    cutoff_ties: list[list[str]] = Field(default_factory=list)
    extra_task_ids: list[str] = Field(default_factory=list)
    extra_candidate_task_pairs: int = 0
    abstained_at_cutoff: bool = False
    resolved_objective_scores: dict[str, dict[str, float]] = Field(default_factory=dict)


class ScreeningAudit(BaseModel):
    """DEV-only screening summary. Task ids are public DEV ids, never sealed data."""

    model_config = ConfigDict(extra="forbid")
    strategy: str = "full"
    objective: str = "quality"
    validated: list[str]
    kept: list[str]
    stages: list[ScreeningStage]
    candidate_task_pairs: int


@dataclass
class RoundData:
    round_id: str
    decision: SelectionDecision
    evidence: EvidencePack | None
    attempts: list[Attempt]
    proposals: dict[str, Proposal]
    diffs: dict[str, str]
    config: RoundConfig | None
    screening: ScreeningAudit | None
    mtime: float


@dataclass
class RunData:
    run: RunRecord
    spans: list[Span]
    world: dict[str, Any] | None
    fixture_id: str | None


@dataclass
class Store:
    root: Path
    problems: list[str] = field(default_factory=list)
    experiments: dict[str, PairedReport] = field(default_factory=dict)
    rounds: dict[str, RoundData] = field(default_factory=dict)
    evolutions: list[dict[str, Any]] = field(default_factory=list)
    releases: list[dict[str, Any]] = field(default_factory=list)
    registry: list[dict[str, Any]] = field(default_factory=list)
    run_ids: set[str] = field(default_factory=set)
    trace_to_run: dict[str, str] = field(default_factory=dict)
    manifests: dict[str, dict[str, Any]] = field(default_factory=dict)
    _runs: dict[str, RunData | None] = field(default_factory=dict)
    _public_inputs: set[tuple[str, str, str]] | None = None

    # -------------------------------------------------------------- guard

    def _sealed_base(self) -> Path:
        return sealed_dir("_").parent

    def allowed(self, path: Path) -> bool:
        """False for anything inside the sealed directory, wherever it is configured."""
        try:
            resolved = path.resolve()
            return not resolved.is_relative_to(self._sealed_base())
        except OSError:
            return False

    def readable_file(self, path: Path) -> bool:
        """A regular readable input which cannot reach the sealed directory through a link."""
        return path.is_file() and self.allowed(path)

    def _children(self, name: str) -> list[Path]:
        directory = self.root / name
        if not directory.is_dir() or not self.allowed(directory):
            return []
        return sorted(
            p for p in directory.iterdir() if ARTIFACT_ID.match(p.name) and self.allowed(p)
        )

    def _problem(self, path: Path, exc: Exception) -> None:
        self.problems.append(f"{path.relative_to(self.root)}: {type(exc).__name__}")

    # -------------------------------------------------------------- load

    @classmethod
    def load(cls, root: Path) -> Store:
        store = cls(root=root.resolve())
        if not store.allowed(store.root):
            raise ValueError("the artifact root is inside the sealed directory; refusing to read")
        store._load_manifests()
        store._load_experiments()
        store._load_rounds()
        store._load_evolutions()
        store._load_releases()
        store._load_registry()
        for path in store._children("runs"):
            run = path / "run.json"
            if (
                RUN_ID.match(path.name)
                and store.readable_file(run)
                and store.is_public_run(path.name)
            ):
                store.run_ids.add(path.name)
                store.trace_to_run[short_id("tr", path.name)] = path.name
        return store

    def _load_manifests(self) -> None:
        directory = self.root / "harnesses"
        if not directory.is_dir():
            return
        for path in sorted(directory.iterdir()):
            manifest = path / "harness.yaml"
            if (
                re.fullmatch(r"[0-9a-f]{64}", path.name)
                and self.allowed(path)
                and self.readable_file(manifest)
            ):
                try:
                    data = yaml.safe_load(manifest.read_text())
                except yaml.YAMLError as exc:
                    self._problem(manifest, exc)
                    continue
                if isinstance(data, dict):
                    self.manifests[path.name] = data

    def _load_experiments(self) -> None:
        for path in self._children("experiments"):
            report_path = path / "report.json"
            if not self.readable_file(report_path):
                self._problem(path, ValueError("unsafe or missing report"))
                continue
            try:
                report = PairedReport.model_validate(_read_report(report_path))
            except (OSError, ValueError, ValidationError) as exc:
                self._problem(path, exc)
                continue
            if report.dataset.get("split") == "sealed":
                continue  # sealed results are shown only as the release record's aggregates
            if report.experiment_id != path.name:
                self._problem(path, ValueError("experiment id does not match its directory"))
                continue  # the id names a generated file; never trust it to be a safe path
            self.experiments[report.experiment_id] = report

    def _load_rounds(self) -> None:
        for path in self._children("rounds"):
            decision_path = path / "decision.json"
            if self.readable_file(path / "incomplete.json") and not self.readable_file(
                decision_path
            ):
                continue
            if not self.readable_file(decision_path):
                self._problem(path, ValueError("unsafe or missing decision"))
                continue
            try:
                decision = SelectionDecision.model_validate(read_json(decision_path))
                evidence_path = path / "evidence.json"
                attempts_path = path / "attempts.json"
                config_path = path / "config.json"
                screening_path = path / "screening.json"
                evidence = (
                    EvidencePack.model_validate(read_json(evidence_path))
                    if self.readable_file(evidence_path)
                    else None
                )
                attempts = (
                    [Attempt.model_validate(a) for a in read_json(attempts_path)]
                    if self.readable_file(attempts_path)
                    else []
                )
                config = (
                    RoundConfig.model_validate(read_json(config_path))
                    if self.readable_file(config_path)
                    else None
                )
                screening = (
                    ScreeningAudit.model_validate(read_json(screening_path))
                    if self.readable_file(screening_path)
                    else None
                )
                proposals: dict[str, Proposal] = {}
                diffs: dict[str, str] = {}
                proposal_dir = path / "proposals"
                if proposal_dir.is_dir() and not self.allowed(proposal_dir):
                    raise ValueError("unsafe proposals directory")
                for item in (
                    sorted(proposal_dir.glob("prop_*.json")) if proposal_dir.is_dir() else []
                ):
                    if not self.readable_file(item):
                        raise ValueError("unsafe proposal")
                    proposal = Proposal.model_validate(read_json(item))
                    proposals[proposal.proposal_id] = proposal
                    diff = item.with_suffix(".diff")
                    if self.readable_file(diff):
                        diffs[proposal.proposal_id] = diff.read_text()
            except (OSError, ValueError, ValidationError) as exc:
                self._problem(path, exc)
                continue
            if decision.round_id != path.name:
                self._problem(path, ValueError("round id does not match its directory"))
                continue
            self.rounds[decision.round_id] = RoundData(
                round_id=decision.round_id,
                decision=decision,
                evidence=evidence,
                attempts=attempts,
                proposals=proposals,
                diffs=diffs,
                config=config,
                screening=screening,
                mtime=decision_path.stat().st_mtime,
            )

    def _load_evolutions(self) -> None:
        for path in self._children("evolution"):
            summary_path = path / "summary.json"
            if not self.readable_file(summary_path):
                self._problem(path, ValueError("unsafe or missing summary"))
                continue
            try:
                summary = read_json(summary_path)
            except (OSError, ValueError) as exc:
                self._problem(path, exc)
                continue
            if isinstance(summary, dict):
                summary["_mtime"] = summary_path.stat().st_mtime
                self.evolutions.append(summary)
        self.evolutions.sort(key=lambda s: s["_mtime"], reverse=True)

    def _load_releases(self) -> None:
        for path in self._children("releases"):
            release_path = path / "release.json"
            if not self.readable_file(release_path):
                self._problem(path, ValueError("unsafe or missing release"))
                continue
            try:
                raw = ReleaseRecord.model_validate(
                    _read_report(release_path, release=True)
                ).model_dump()
            except (OSError, ValueError, ValidationError) as exc:
                self._problem(path, exc)
                continue
            holdout = raw.get("holdout") or {}
            view: dict[str, Any] = {k: raw.get(k) for k in RELEASE_FIELDS}
            view["holdout"] = {k: holdout.get(k) for k in HOLDOUT_AGGREGATES}
            view["holdout"]["dataset"] = {
                k: (holdout.get("dataset") or {}).get(k)
                for k in ("id", "split", "version", "checksum")
            }
            view["holdout"]["n_critical_regressions"] = len(
                holdout.get("critical_regressions") or []
            )
            view["holdout"]["per_category"] = {
                str(name): {
                    k: cat.get(k)
                    for k in ("n", "success_baseline", "success_candidate", "delta_pp")
                }
                for name, cat in (holdout.get("per_category") or {}).items()
                if isinstance(cat, dict)
            }
            view["shadow"] = self._shadow_checks(path / "shadow")
            patch = path / "patch.diff"
            view["patch"] = patch.read_text() if self.readable_file(patch) else ""
            view["_mtime"] = release_path.stat().st_mtime
            self.releases.append(view)
        self.releases.sort(key=lambda r: r["_mtime"], reverse=True)

    def _shadow_checks(self, directory: Path) -> list[dict[str, Any]]:
        """Summaries of shadow checks (ADR-0008), if the release has any. Per-request rows
        are left out; the stream is built from DEV inputs, but the summary is what a
        reviewer needs."""
        checks: list[dict[str, Any]] = []
        if not directory.is_dir() or not self.allowed(directory):
            return checks
        for path in sorted(directory.glob("*.json")):
            if not self.readable_file(path):
                self._problem(path, ValueError("unsafe shadow report"))
                continue
            try:
                raw = read_json(path)
                if not isinstance(raw, dict):
                    raise ValueError("a shadow check is not an object")
                ShadowSummary.model_validate({k: raw.get(k) for k in ShadowSummary.model_fields})
            except (OSError, ValueError, ValidationError) as exc:
                self._problem(path, exc)
                continue
            checks.append({k: raw.get(k) for k in SHADOW_FIELDS})
        return checks

    def _load_registry(self) -> None:
        path = self.root / "registry.jsonl"
        if not self.readable_file(path):
            return
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    RegistryEvent.model_validate(event)
            except (ValueError, ValidationError) as exc:
                self._problem(path, exc)
                continue
            if isinstance(event, dict):
                self.registry.append(event)

    # -------------------------------------------------------------- runs

    def _public_task_inputs(self) -> set[tuple[str, str, str]]:
        """Public task inputs allowed in trace pages.

        A run record has no split field. The dashboard therefore requires the capsule's
        fixture id, task id and query to occur in a DEV or SELECTION JSONL file before
        it renders spans, cassettes or model output. Unknown provenance is omitted.
        """
        if self._public_inputs is not None:
            return self._public_inputs
        known: set[tuple[str, str, str]] = set()
        directory = public_dir("_").parent
        if directory.is_dir() and self.allowed(directory):
            for dataset in directory.iterdir():
                if not dataset.is_dir() or not self.allowed(dataset):
                    continue
                for split in ("dev.jsonl", "selection.jsonl"):
                    path = dataset / split
                    if not self.readable_file(path):
                        continue
                    try:
                        for item in read_jsonl(path):
                            if isinstance(item, dict):
                                task_id, query = item.get("id"), item.get("query")
                                if isinstance(task_id, str) and isinstance(query, str):
                                    known.add((dataset.name, task_id, query))
                    except (OSError, ValueError):
                        self._problem(path, ValueError("unreadable public task file"))
        self._public_inputs = known
        return known

    def is_public_run(self, run_id: str) -> bool:
        """True only when the capsule proves that the trace input is public."""
        capsule = self.root / "runs" / run_id / "capsule.json"
        if not self.readable_file(capsule):
            return False
        try:
            raw = read_json(capsule)
            input_ = raw.get("task_input") if isinstance(raw, dict) else None
            fixture_id = raw.get("fixture_id") if isinstance(raw, dict) else None
            task_id = input_.get("task_id") if isinstance(input_, dict) else None
            query = input_.get("query") if isinstance(input_, dict) else None
        except (OSError, ValueError):
            return False
        return (
            isinstance(fixture_id, str)
            and isinstance(task_id, str)
            and isinstance(query, str)
            and (fixture_id, task_id, query) in self._public_task_inputs()
        )

    def run_key(self, run_id: str) -> tuple[str, str, str, str] | None:
        """``(mode, harness_sha, task_id, fixture_sha)`` from run.json alone, without
        loading or caching spans, or None if the record cannot be read."""
        if run_id not in self.run_ids:
            return None
        try:
            path = self.root / "runs" / run_id / "run.json"
            if not self.readable_file(path):
                return None
            r = RunRecord.model_validate(read_json(path))
        except (OSError, ValueError, ValidationError):
            return None  # reported when (and if) the run is loaded for a page
        return r.mode, r.harness_sha, r.task_id, r.fixture_sha

    def run(self, run_id: str) -> RunData | None:
        if run_id in self._runs:
            return self._runs[run_id]
        data: RunData | None = None
        if run_id in self.run_ids:
            directory = self.root / "runs" / run_id
            try:
                record_path = directory / "run.json"
                if not self.readable_file(record_path) or not self.is_public_run(run_id):
                    raise ValueError("unsafe or unverified run provenance")
                record = RunRecord.model_validate(read_json(record_path))
                spans_path = directory / "spans.jsonl"
                spans = (
                    [Span.model_validate(s) for s in read_jsonl(spans_path)]
                    if self.readable_file(spans_path)
                    else []
                )
                world_path = directory / "world.json"
                world = read_json(world_path) if self.readable_file(world_path) else None
                capsule_path = directory / "capsule.json"
                fixture_id = (
                    read_json(capsule_path).get("fixture_id")
                    if self.readable_file(capsule_path)
                    else None
                )
                data = RunData(record, spans, world, fixture_id)
            except (OSError, ValueError, ValidationError) as exc:
                self._problem(directory, exc)
        self._runs[run_id] = data
        return data

    # -------------------------------------------------------------- harnesses

    def harness_label(self, sha: str | None) -> str:
        if not sha:
            return "–"
        manifest = self.manifests.get(sha)
        if manifest is None:
            return sha[:12]
        return f"{manifest.get('harness_id', '?')} {manifest.get('version', '')} · {sha[:12]}"

    def adapter_of(self, sha: str) -> str | None:
        adapter = self.manifests.get(sha, {}).get("adapter")
        return str(adapter) if adapter else None
