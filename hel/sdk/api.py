"""Local-first SDK facade. No consumer needs an import from ``hel.core`` or ``hel.*``."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from hel.control.policy import Objective, load_gate
from hel.core.adapter import AgentAdapter, get_adapter, register
from hel.core.harness import Harness
from hel.core.harness import load_harness as _load_harness
from hel.core.types import PairedReport, RunRecord, ScoredRun, Span
from hel.evaluation.compare import compare_paired
from hel.evaluation.datasets import Dataset
from hel.evaluation.datasets import load_dataset as _load_dataset
from hel.evaluation.report import save
from hel.evaluation.runner import evaluate as _evaluate
from hel.evaluation.runner import load_spans, summarize
from hel.evolution.proposer import Proposer
from hel.evolution.recipes import list_recipes, resolve_recipe
from hel.evolution.round import EvolutionResult
from hel.evolution.round import evolve as _evolve
from hel.replay.engine import PlaybackResult, checkpoint_fork, event_playback, snapshot_rerun

SDK_VERSION = "1"
_DATASET_ID = re.compile(r"[a-z][a-z0-9-]*-v[1-9][0-9]*")
_BUILTIN_IDS = {
    "search",
    "orders",
    "search-llm",
    "orders-llm",
    "runtime-helpdesk",
    "tau-retail-sdk",
}
_LOCAL_ADAPTERS = {"search", "orders", "runtime-helpdesk"}


class CapabilityError(ValueError):
    """The selected adapter cannot perform a requested supported SDK operation."""


class AdapterCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str
    deterministic: bool
    stateful: bool
    repeats: int = Field(ge=1)
    max_workers: int = Field(ge=1)
    replay_modes: tuple[str, ...]


class EvaluationRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_id: str
    split: Literal["dev", "selection"]
    repeat: int = Field(default=0, ge=0)


class ModelUsage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    calls: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class EvaluationResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    request: EvaluationRequest
    runs: tuple[ScoredRun, ...]
    summary: dict[str, float]
    model_usage: ModelUsage


class ReplayRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(pattern=r"^run_[a-f0-9]{12}$")
    mode: Literal["event", "rerun", "fork"] = "event"
    harness_path: Path | None = None
    at: int | None = Field(default=None, ge=0)


def _usage(run_id: str) -> ModelUsage:
    spans: list[Span] = load_spans(run_id)
    calls = [span for span in spans if span.operation == "model.call"]
    usages = []
    for span in calls:
        if not isinstance(span.output, dict):
            continue
        nested = span.output.get("output")
        usage = nested.get("usage") if isinstance(nested, dict) else span.output.get("usage")
        if isinstance(usage, dict):
            usages.append(usage)
    return ModelUsage(
        calls=len(calls),
        input_tokens=sum(int(item.get("input_tokens", 0)) for item in usages),
        output_tokens=sum(int(item.get("output_tokens", 0)) for item in usages),
    )


def register_adapter(adapter: AgentAdapter) -> None:
    required = (
        "agent_id",
        "stateful",
        "deterministic",
        "repeats",
        "max_workers",
        "validate",
        "tools",
        "fixture_sha",
        "run",
    )
    missing = [name for name in required if not hasattr(adapter, name)]
    if missing:
        raise CapabilityError(f"adapter is missing required capabilities: {', '.join(missing)}")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", adapter.agent_id):
        raise CapabilityError("invalid adapter ID")
    if adapter.repeats < 1 or adapter.max_workers < 1:
        raise CapabilityError("adapter repeats and max_workers must be positive")
    if adapter.agent_id in _BUILTIN_IDS or adapter.agent_id in _LOCAL_ADAPTERS:
        raise CapabilityError("built-in adapter IDs are reserved")
    if getattr(adapter, "local_only", False) is not True:
        raise CapabilityError("SDK adapters must declare local_only=True")
    if adapter.deterministic is not True:
        raise CapabilityError("SDK local adapters must declare deterministic=True")
    register(adapter)
    _LOCAL_ADAPTERS.add(adapter.agent_id)


def adapter_capabilities(agent_id: str) -> AdapterCapabilities:
    adapter = get_adapter(agent_id)
    modes = ("event", "rerun", "fork") if adapter.stateful else ("event", "rerun")
    return AdapterCapabilities(
        agent_id=adapter.agent_id,
        deterministic=adapter.deterministic,
        stateful=adapter.stateful,
        repeats=adapter.repeats,
        max_workers=adapter.max_workers,
        replay_modes=modes,
    )


def evaluator_versions() -> dict[str, str]:
    return {
        "sdk": SDK_VERSION,
        "scoring": "ranked_retrieval_v1",
        "world": "world_state_v1",
        "business_profile": "payment-joint-v3",
        "paired_report": "v1",
    }


def recipes() -> tuple[dict[str, object], ...]:
    """Discover supported, versioned recipes without importing recipe internals."""

    return tuple(recipe.describe() for recipe in list_recipes())


def load_harness(path: str | Path) -> Harness:
    return _load_harness(Path(path))


def load_dataset(dataset_id: str, split: Literal["dev", "selection"]) -> Dataset:
    if split not in ("dev", "selection"):
        raise CapabilityError("SDK accepts only public dev or selection splits")
    if not _DATASET_ID.fullmatch(dataset_id):
        raise CapabilityError("dataset_id must be a versioned identifier, not a path")
    return _load_dataset(dataset_id, split)


def _require_local(harness: Harness) -> None:
    if harness.manifest.adapter not in _LOCAL_ADAPTERS:
        raise CapabilityError(
            f"adapter {harness.manifest.adapter!r} is not local-only; "
            "SDK offline operations refuse it"
        )


def evaluate(harness: Harness, request: EvaluationRequest) -> EvaluationResult:
    _require_local(harness)
    dataset = load_dataset(request.dataset_id, request.split)
    runs = tuple(_evaluate(harness, dataset, repeat=request.repeat))
    usage = ModelUsage(calls=0, input_tokens=0, output_tokens=0)
    for run in runs:
        item = _usage(run.run.run_id)
        usage = ModelUsage(
            calls=usage.calls + item.calls,
            input_tokens=usage.input_tokens + item.input_tokens,
            output_tokens=usage.output_tokens + item.output_tokens,
        )
    return EvaluationResult(
        request=request, runs=runs, summary=summarize(list(runs)), model_usage=usage
    )


def replay(request: ReplayRequest) -> PlaybackResult | RunRecord:
    if request.mode == "event":
        return event_playback(request.run_id)
    if request.harness_path is None:
        raise CapabilityError(f"{request.mode} replay requires harness_path")
    harness = load_harness(request.harness_path)
    _require_local(harness)
    if request.mode == "rerun":
        return snapshot_rerun(request.run_id, harness)
    if not adapter_capabilities(harness.manifest.adapter).stateful:
        raise CapabilityError("checkpoint fork requires a stateful adapter")
    if request.at is None:
        raise CapabilityError("fork replay requires at")
    return checkpoint_fork(request.run_id, harness, request.at)


def report(
    baseline: Harness, candidate: Harness, dataset: Dataset, out: str | Path
) -> PairedReport:
    _require_local(baseline)
    _require_local(candidate)
    result = compare_paired(baseline, candidate, dataset)
    save(result, Path(out))
    return result


def evolve(
    harness: Harness,
    dev: Dataset,
    selection: Dataset,
    recipe_id: str = "default-v1",
    *,
    objective: Objective | None = None,
    compose: bool = False,
    probe_dev: bool = False,
) -> EvolutionResult:
    _require_local(harness)
    from hel.adapters import PROPOSERS

    def factory(adapter: str, proposer_name: str) -> Proposer:
        try:
            return PROPOSERS[(adapter, proposer_name)]()
        except KeyError as exc:
            raise CapabilityError(
                f"no supported proposer {proposer_name!r} for {adapter!r}"
            ) from exc

    proposer, recipe = resolve_recipe(recipe_id, harness.manifest.adapter, factory, budget_usd=None)
    return _evolve(
        harness,
        dev,
        selection,
        proposer,
        load_gate(objective=objective),
        compose=compose,
        probe_dev=probe_dev,
        screening=recipe.recipe.screening,
        recipe=recipe,
    )
