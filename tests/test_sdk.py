"""Consumer-facing SDK conformance: imports are exclusively from ``hel.sdk``."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hel.sdk import (
    CapabilityError,
    EvaluationRequest,
    ReplayRequest,
    adapter_capabilities,
    evaluate,
    evaluator_versions,
    evolve,
    load_dataset,
    load_harness,
    recipes,
    replay,
)


def test_deterministic_adapter_evaluates_and_event_replays(lab: Path) -> None:
    harness = load_harness(lab / "harnesses" / "search-agent")
    result = evaluate(harness, EvaluationRequest(dataset_id="search-v1", split="dev"))

    assert result.runs and result.summary["n_tasks"] == len(result.runs)
    assert result.model_usage.calls == 0
    played = replay(ReplayRequest(run_id=result.runs[0].run.run_id))
    assert played.passed and played.live_tool_calls == 0


def test_recorded_stateful_adapter_exposes_fork_and_capability_errors(lab: Path) -> None:
    harness = load_harness(lab / "harnesses" / "orders-agent")
    dataset = load_dataset("orders-v1", "dev")
    result = evaluate(harness, EvaluationRequest(dataset_id="orders-v1", split="dev"))

    assert adapter_capabilities("orders").stateful
    stateful_run = next(row for row in result.runs if row.task.world is not None)
    replayed = replay(ReplayRequest(run_id=stateful_run.run.run_id))
    assert replayed.passed
    with pytest.raises(CapabilityError, match="requires harness_path"):
        replay(ReplayRequest(run_id=stateful_run.run.run_id, mode="rerun"))
    with pytest.raises(CapabilityError, match="stateful"):
        replay(
            ReplayRequest(
                run_id=stateful_run.run.run_id,
                mode="fork",
                harness_path=lab / "harnesses" / "search-agent",
                at=0,
            )
        )
    assert dataset.split == "dev"


def test_sdk_refuses_provider_adapter_and_discovers_staged_recipe(lab: Path) -> None:
    provider = load_harness(lab / "harnesses" / "search-llm-agent")
    with pytest.raises(CapabilityError, match="local-only"):
        evaluate(provider, EvaluationRequest(dataset_id="search-v1", split="dev"))
    with pytest.raises(CapabilityError, match="not a path"):
        load_dataset("../search-v1", "dev")

    names = {recipe["id"] for recipe in recipes()}
    assert "staged-v1" in names
    assert evaluator_versions()["world"] == "world_state_v1"
    assert evaluator_versions()["business_profile"] == "payment-joint-v3"

    harness = load_harness(lab / "harnesses" / "search-agent")
    outcome = evolve(
        harness,
        load_dataset("search-v1", "dev"),
        load_dataset("search-v1", "selection"),
        "staged-v1",
    )
    assert outcome.rounds


def test_external_adapter_example_runs_without_an_undocumented_path_argument() -> None:
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "examples/sdk_adapter.py"],
        cwd=root,
        capture_output=True,
        check=True,
        text=True,
    )
    assert json.loads(result.stdout) == {"tasks": 2, "replay": True, "model_calls": 0}
