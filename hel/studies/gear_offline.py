"""Bindings for the one approved public P14 fixture. Does not launch an engine."""

from __future__ import annotations

import json
from pathlib import Path

from hel.studies.gear_comparison import (
    ComparisonRequest,
    FrozenComparison,
    ProtocolError,
    freeze,
)
from hel.studies.gear_evaluator import CATALOG, DEV, DevEvaluator

PROTOCOL = "docs/research/p14-offline-v1"
HARNESS = "tests/fixtures/search-agent-v0.1.0"
HARNESS_SHA = "12243715f0d65ef7303e66700add680046f53de9ffa744e9f8a2b98bf1b97626"
REQUIRED = {
    "hel/studies/gear_offline.py",
    "hel/studies/gear_comparison.py",
    "hel/studies/gear_evaluator.py",
    "hel/evaluation/scorers.py",
    "hel/adapters/search/agent.py",
    "hel/adapters/search/proposer.py",
    "hel/adapters/search/index.py",
    "hel/adapters/search/policies.py",
    "hel/adapters/search/text.py",
}


def freeze_public(request: ComparisonRequest, repo: Path) -> FrozenComparison:
    """Bind the abstract schema to known public files before reading supplied paths."""
    if (
        request.task_manifest_path != f"{PROTOCOL}/task-manifest.json"
        or request.evaluator_contract_path != f"{PROTOCOL}/evaluator-contract.md"
        or request.starting_harness_path != HARNESS
        or request.starting_harness_sha256 != HARNESS_SHA
        or not REQUIRED.issubset(request.hel_scope)
    ):
        raise ProtocolError("Unexpected public fixture, harness or evaluator scope")
    if (
        request.budget.usd_total != 0
        or any(type(seed) is not int or seed < 0 for seed in request.seeds)
        or request.evaluation_blocks_per_engine != 2
        or request.candidates_per_engine != 2
    ):
        raise ProtocolError("Only paired zero-cost baseline and candidate blocks permitted")
    protocol = freeze(request, repo)
    manifest = json.loads((repo / request.task_manifest_path).read_text())
    expected = {
        "dataset_id": "search-v1",
        "dataset_version": "2026-11-15",
        "split": "dev",
        "path": "datasets/search-v1/dev.jsonl",
        "count": 117,
        "sha256": DEV,
        "catalog_path": "datasets/search-v1/catalog.json",
        "catalog_sha256": CATALOG,
    }
    if manifest["task_sources"] != [expected] or manifest["starting_harness"] != {
        "path": HARNESS,
        "tree_sha256": HARNESS_SHA,
    }:
        raise ProtocolError("Unexpected public data source")
    if len(DevEvaluator(repo).inputs()) != request.task_count:
        raise ProtocolError("Public DEV exposure differs from the protocol")
    return protocol
