"""Frozen, offline-only admission records for a HEL versus Gear comparison."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path

from hel.core.util import canonical_json, sha256_file, sha256_text

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_GEAR_REMOTE = "https://github.com/rsi-gear/gear.git"
_GEAR_REVISION = "8759626a91fbaf8955696489fff9e57427032d6a"


class ProtocolError(ValueError):
    """The preregistration is incomplete or cannot support a matched study."""


@dataclass(frozen=True)
class ModelPin:
    provider: str
    model_id: str
    effort: str
    version: str


@dataclass(frozen=True)
class Budget:
    """Ceilings include successful, failed and retried attempts."""

    usd_total: float
    wall_seconds_total: int
    attempts_per_engine: int
    task_executions_per_engine: int


@dataclass(frozen=True)
class ComparisonRequest:
    """Human-authored P14 contract before exact HEL file pins are added."""

    study_id: str
    gear_remote: str
    gear_revision: str
    hel_revision: str
    hel_scope: tuple[str, ...]
    task_manifest_path: str
    shared_task_manifest_sha256: str
    evaluator_contract_path: str
    shared_evaluator_revision: str
    starting_harness_path: str
    starting_harness_sha256: str
    optimizer: ModelPin
    executor: ModelPin
    seeds: tuple[int, ...]
    repeats: int
    task_count: int
    evaluation_blocks_per_engine: int
    candidates_per_engine: int
    allowed_mutations: tuple[str, ...]
    bootstrap_resamples: int
    confidence_level: float
    budget: Budget
    minimum_detectable_gain_pp: float
    primary_metric: str
    secondary_metrics: tuple[str, ...]
    missing_run_policy: str
    no_winner_rule: str
    mode: str = "offline_dry_run"


@dataclass(frozen=True)
class PinnedFile:
    path: str
    sha256: str


@dataclass(frozen=True)
class FrozenComparison:
    request: ComparisonRequest
    hel_files: tuple[PinnedFile, ...]
    protocol_sha256: str

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 2,
            "mode": self.request.mode,
            "engines": ["gear", "hel"],
            "request": {
                **asdict(self.request),
                "optimizer": asdict(self.request.optimizer),
                "executor": asdict(self.request.executor),
                "budget": asdict(self.request.budget),
            },
            "hel_files": [asdict(item) for item in self.hel_files],
            "constraints": {
                "shared_external_evaluator": True,
                "independent_stores": True,
                "same_task_interface": "declared public DEV manifest only",
                "same_tool_permissions": "none",
                "include_failed_attempts_and_overhead": True,
                "holdout_feedback": "forbidden",
                "sealed_queries": "forbidden",
                "live_execution": "forbidden",
                "decision_scope": "offline_parity_no_winner",
            },
        }


def freeze(request: ComparisonRequest, repo: Path) -> FrozenComparison:
    """Validate and hash the exact public P14.1 contract without running engines."""
    root = repo.resolve()
    _validate_request(request, root)
    files = tuple(_pin_path(root, relative) for relative in sorted(request.hel_scope))
    provisional = FrozenComparison(request, files, "")
    return FrozenComparison(request, files, sha256_text(canonical_json(provisional.to_dict())))


def verify(frozen: FrozenComparison, repo: Path) -> None:
    """Refuse a changed source, manifest, harness, evaluator or protocol."""
    refreshed = freeze(frozen.request, repo)
    if refreshed.hel_files != frozen.hel_files:
        raise ProtocolError("HEL comparison scope no longer matches pinned file hashes")
    if refreshed.protocol_sha256 != frozen.protocol_sha256:
        raise ProtocolError("comparison protocol checksum does not match its contents")


def admission(frozen: FrozenComparison, repo: Path) -> tuple[bool, str]:
    """Report that P14.1 remains pending independent review, never execution."""
    try:
        verify(frozen, repo)
    except ProtocolError as error:
        return False, str(error)
    if frozen.request.budget.usd_total != 0:
        return False, "offline dry run requires a zero USD ceiling"
    return False, "OFFLINE_DRY_RUN_PENDING_INDEPENDENT_REVIEW"


def tree_sha256(directory: Path) -> str:
    """Hash a non-symlink public file tree by relative path and file digest."""
    raw = directory
    if raw.is_symlink():
        raise ProtocolError("tree hash refuses symlinked directories")
    root = raw.resolve()
    if not root.is_dir():
        raise ProtocolError("tree hash requires a public non-symlink directory")
    if _forbidden_parts(root.parts):
        raise ProtocolError("tree hash refuses credentials, selection or sealed material")
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ProtocolError("tree hash refuses symlinks")
        relative = path.relative_to(root)
        if _forbidden_parts(relative.parts):
            raise ProtocolError("tree hash refuses credentials, selection or sealed material")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ProtocolError("tree hash requires regular files")
        rows.append({"path": relative.as_posix(), "sha256": sha256_file(path)})
    if not rows:
        raise ProtocolError("tree hash requires at least one file")
    return sha256_text(canonical_json(rows))


def _validate_request(request: ComparisonRequest, root: Path) -> None:
    if not request.study_id or not request.primary_metric:
        raise ProtocolError("study ID and primary metric are required")
    for value, name in (
        (request.study_id, "study ID"),
        (request.primary_metric, "primary metric"),
        (request.missing_run_policy, "missing-run policy"),
        (request.no_winner_rule, "no-winner rule"),
    ):
        _reject_placeholder(value, name)
    if request.gear_remote != _GEAR_REMOTE or request.gear_revision != _GEAR_REVISION:
        raise ProtocolError("Gear must use the preregistered canonical public pin")
    if request.hel_revision != _head_revision(root):
        raise ProtocolError("HEL revision must equal the current repository HEAD")
    if not request.hel_scope or len(set(request.hel_scope)) != len(request.hel_scope):
        raise ProtocolError("HEL comparison scope is required and cannot contain duplicates")
    for relative in request.hel_scope:
        _pin_path(root, relative)
    for digest, name in (
        (request.shared_task_manifest_sha256, "shared task manifest"),
        (request.shared_evaluator_revision, "shared evaluator revision"),
        (request.starting_harness_sha256, "starting harness"),
    ):
        if not _SHA256.fullmatch(digest) or digest == "0" * 64:
            raise ProtocolError(f"{name} must be a non-placeholder SHA-256 digest")
    if len(request.seeds) < 2 or len(set(request.seeds)) != len(request.seeds):
        raise ProtocolError("at least two distinct seeds are required")
    for count, name in (
        (request.repeats, "repeats"),
        (request.task_count, "task count"),
        (request.evaluation_blocks_per_engine, "evaluation blocks"),
        (request.candidates_per_engine, "candidates per engine"),
        (request.bootstrap_resamples, "bootstrap resamples"),
    ):
        if type(count) is not int or count < 1:
            raise ProtocolError(f"{name} must be a positive integer")
    if request.evaluation_blocks_per_engine < 2:
        raise ProtocolError("evaluation blocks must include starting state and finalist")
    if request.candidates_per_engine < 2:
        raise ProtocolError("at least a starting state and candidate are required")
    if request.bootstrap_resamples < 10_000:
        raise ProtocolError("bootstrap requires at least 10000 resamples")
    if not _finite_number(request.confidence_level) or request.confidence_level != 0.95:
        raise ProtocolError("confidence level must be the preregistered 0.95")
    if request.allowed_mutations != ("policies/constraints.yaml:negation_handling:off->filter",):
        raise ProtocolError("only the preregistered shared declarative operator is permitted")
    budget = request.budget
    if (
        not _finite_number(budget.usd_total)
        or budget.usd_total < 0
        or any(
            type(value) is not int or value < 1
            for value in (
                budget.wall_seconds_total,
                budget.attempts_per_engine,
                budget.task_executions_per_engine,
            )
        )
    ):
        raise ProtocolError("budget ceilings are invalid")
    attempts = len(request.seeds) * request.repeats
    executions = attempts * request.task_count * request.evaluation_blocks_per_engine
    if budget.attempts_per_engine != attempts:
        raise ProtocolError("attempt ceiling must equal seeds multiplied by repeats")
    if budget.task_executions_per_engine != executions:
        raise ProtocolError("task-execution ceiling must equal the declared paired blocks")
    if (
        not _finite_number(request.minimum_detectable_gain_pp)
        or request.minimum_detectable_gain_pp <= 0
    ):
        raise ProtocolError("minimum detectable gain must be positive")
    if len(set(request.secondary_metrics)) != len(request.secondary_metrics):
        raise ProtocolError("secondary metrics must be unique")
    if request.mode != "offline_dry_run":
        raise ProtocolError("P14.1 may freeze only offline_dry_run")
    for pin in (request.optimizer, request.executor):
        if not all((pin.provider, pin.model_id, pin.effort, pin.version)):
            raise ProtocolError("model pins require provider, ID, effort and version")
        for value in (pin.provider, pin.model_id, pin.effort, pin.version):
            _reject_placeholder(value, "model pin")
    manifest = _public_file(root, request.task_manifest_path, "task manifest")
    if manifest.suffix != ".json" or sha256_file(manifest) != request.shared_task_manifest_sha256:
        raise ProtocolError("task manifest hash does not match the reviewed public manifest")
    _validate_manifest(manifest, request.task_count)
    evaluator = _public_file(root, request.evaluator_contract_path, "evaluator contract")
    if sha256_file(evaluator) != request.shared_evaluator_revision:
        raise ProtocolError("evaluator contract hash does not match")
    harness = _public_directory(root, request.starting_harness_path, "starting harness")
    if tree_sha256(harness) != request.starting_harness_sha256:
        raise ProtocolError("starting harness hash does not match")


def _head_revision(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ProtocolError("HEL repository HEAD is unavailable") from error
    head = result.stdout.strip()
    if not _GIT_SHA.fullmatch(head):
        raise ProtocolError("HEL repository HEAD is invalid")
    return head


def _pin_path(root: Path, relative: str) -> PinnedFile:
    if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ProtocolError("HEL scope paths must be non-empty relative paths")
    if (
        not relative.startswith("hel/")
        or Path(relative).as_posix() != relative
        or Path(relative).suffix != ".py"
    ):
        raise ProtocolError("HEL scope must contain only HEL Python source files")
    path = _public_file(root, relative, "HEL scope")
    return PinnedFile(relative, sha256_file(path))


def _public_file(root: Path, relative: str, name: str) -> Path:
    path = _no_symlink_path(root, relative, name)
    if not path.is_file():
        raise ProtocolError(f"{name} is unavailable")
    return path


def _public_directory(root: Path, relative: str, name: str) -> Path:
    path = _no_symlink_path(root, relative, name)
    if not path.is_dir():
        raise ProtocolError(f"{name} is unavailable")
    return path


def _no_symlink_path(root: Path, relative: str, name: str) -> Path:
    if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ProtocolError(f"{name} is not a permitted public path")
    parts = Path(relative).parts
    if _forbidden_parts(parts):
        raise ProtocolError(f"{name} cannot include credentials, selection or sealed material")
    candidate = root
    for part in parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ProtocolError("comparison inputs cannot traverse symlinks")
    resolved = candidate.resolve()
    if root not in resolved.parents:
        raise ProtocolError("comparison input escapes repository")
    return resolved


def _validate_manifest(path: Path, task_count: int) -> None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProtocolError("task manifest is invalid JSON") from error
    if (
        payload.get("visibility") != "public-generated-fixture"
        or payload.get("tool_permissions") != []
    ):
        raise ProtocolError("task manifest must be public and tool-free")
    sources = payload.get("task_sources")
    if not isinstance(sources, list) or not sources:
        raise ProtocolError("task manifest requires public task sources")
    total = 0
    for source in sources:
        if not isinstance(source, dict) or source.get("split") != "dev":
            raise ProtocolError("task manifest permits DEV sources only")
        count = source.get("count")
        if type(count) is not int or count < 1:
            raise ProtocolError("task manifest source count is invalid")
        total += count
    if total != task_count:
        raise ProtocolError("task count does not equal the public manifest")


def _forbidden_parts(parts: tuple[str, ...]) -> bool:
    return any(
        part == ".env"
        or part.startswith(".env.")
        or "sealed" in part.casefold()
        or "selection" in part.casefold()
        for part in parts
    )


def _finite_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)


def _reject_placeholder(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ProtocolError(f"{name} must be nonempty")
    lowered = value.casefold()
    if (
        "replace" in lowered
        or "placeholder" in lowered
        or lowered in {"fixture", "unknown", "todo"}
    ):
        raise ProtocolError(f"{name} cannot be a placeholder")
