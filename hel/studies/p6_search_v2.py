"""Frozen P6 comparison of deterministic screening strategies on search-v2."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.control.policy import GatePolicy
from hel.core.adapter import get_adapter
from hel.core.harness import Harness
from hel.core.types import RunRecord
from hel.core.util import canonical_json, read_json, sha256_text, short_id, write_json
from hel.evaluation.datasets import Dataset
from hel.evolution.round import EvolutionResult, evolve
from hel.evolution.screening import Screening

STUDY_ID = "p6-search-v2-offline-20261216"
DEV_TASKS = 168
SEEDS = (11, 23, 37, 41)
ROUNDS = 1
TASK_BUDGET = 504


@dataclass(frozen=True)
class Strategy:
    name: Literal["full", "predicted", "random", "staged"]
    candidates: int
    keep: int
    bridge_size: int | None = None

    def screening(self, seed: int) -> Screening:
        return Screening(self.name, self.keep, seed, self.bridge_size)


STRATEGIES = (
    Strategy("full", candidates=3, keep=3),
    Strategy("predicted", candidates=5, keep=3),
    Strategy("random", candidates=5, keep=3),
    Strategy("staged", candidates=5, keep=2, bridge_size=102),
)


def frozen_dev(source: Dataset) -> Dataset:
    """Use a deterministic public DEV subset with exactly equal screening budgets."""
    tasks = sorted(source.tasks, key=lambda task: (short_id("p6-dev", task.id), task.id))[
        :DEV_TASKS
    ]
    checksum = sha256_text(canonical_json([task.model_dump(mode="json") for task in tasks]))
    return Dataset(
        source.dataset_id,
        source.version + "+p6-dev-168",
        "dev",
        checksum,
        source.fixture_dir,
        tasks,
    )


def protocol(
    harness: Harness, dev: Dataset, selection: Dataset, gate: GatePolicy
) -> dict[str, Any]:
    """The complete protocol, serialised before the first evaluation."""
    configs = [
        {**asdict(strategy), "seed": seed, "rounds": ROUNDS}
        for seed in SEEDS
        for strategy in STRATEGIES
    ]
    return {
        "study_id": STUDY_ID,
        "schema_version": 1,
        "offline_only": True,
        "harness_sha": harness.sha,
        "adapter": harness.manifest.adapter,
        "dev": {**dev.describe(), "task_ids": [task.id for task in dev.tasks]},
        "selection": selection.describe(),
        "gate": gate.model_dump(mode="json"),
        "strategies": configs,
        "candidate_task_budget_per_run": TASK_BUDGET,
        "stop_rule": "one round per strategy and seed; do not extend a run after selection",
        "primary_metric": "selection strict-success delta in percentage points",
        "uncertainty": "paired family bootstrap 95 percent interval from HEL report",
        "cost_metric": "isolated run-record cost_units, live tool calls and model-call spans",
        "finalist_rule": (
            "among round winners eligible on SELECTION, select greatest selection delta; "
            "break ties by lower cost multiplier, then lexical candidate SHA"
        ),
        "holdout_rule": (
            "This study never runs sealed holdout. One nominated finalist may receive exactly "
            "one existing release check only after human approval."
        ),
    }


def preregister(out: Path, data: dict[str, Any]) -> Path:
    """Persist immutable protocol before creating an artifact store or evaluating a task."""
    path = out / "preregistration.json"
    if path.exists():
        raise FileExistsError(f"Protocol already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=False)
    payload = {"protocol_sha": sha256_text(canonical_json(data)), "protocol": data}
    write_json(path, payload)
    return path


def _raw_cost(store: Path) -> dict[str, float | int]:
    records = [
        RunRecord.model_validate(read_json(path))
        for path in sorted((store / "runs").glob("*/run.json"))
    ]
    model_calls = 0
    for path in sorted((store / "runs").glob("*/spans.jsonl")):
        model_calls += sum(
            1
            for line in path.read_text().splitlines()
            if json.loads(line).get("operation") == "model.call"
        )
    return {
        "run_records": len(records),
        "cost_units": round(sum(record.cost_units for record in records), 7),
        "live_tool_calls": sum(record.live_tool_calls for record in records),
        "model_calls": model_calls,
        "errors": sum(record.status != "ok" for record in records),
    }


def _row(result: EvolutionResult, store: Path, strategy: Strategy, seed: int) -> dict[str, Any]:
    if len(result.rounds) != 1:
        raise ValueError("P6 stop rule requires exactly one completed round")
    round_ = result.rounds[0]
    audit = read_json(round_.directory / "screening.json")
    if audit["candidate_task_pairs"] != TASK_BUDGET:
        raise ValueError(
            f"DEV budget mismatch for {strategy.name}: "
            f"{audit['candidate_task_pairs']} != {TASK_BUDGET}"
        )
    winner = next(
        (
            item
            for item in round_.decision.verdicts
            if item.proposal_id == round_.decision.winner_proposal_id
        ),
        None,
    )
    return {
        "strategy": strategy.name,
        "seed": seed,
        "store": str(store),
        "evolution_id": result.evolution_id,
        "round_id": round_.round_id,
        "screening": audit,
        "decision": round_.decision.decision,
        "winner": None
        if winner is None
        else {
            "sha": winner.candidate_sha,
            "proposal_id": winner.proposal_id,
            "selection_delta_pp": winner.selection_delta_pp,
            "selection_ci95_pp": winner.selection_ci95_pp,
            "cost_multiplier": winner.cost_multiplier,
            "critical_regressions": len(
                round_.selection_reports[winner.proposal_id].critical_regressions
            ),
            "losses": round_.selection_reports[winner.proposal_id].losses,
        },
        "all_verdicts": [item.model_dump(mode="json") for item in round_.decision.verdicts],
        "cost": _raw_cost(store),
        "stop_reason": result.incomplete_reason or "one_round_complete",
    }


def _nominee(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    options = [row for row in rows if row["winner"] is not None]
    if not options:
        return None
    return min(
        options,
        key=lambda row: (
            -float(row["winner"]["selection_delta_pp"]),
            float(row["winner"]["cost_multiplier"]),
            str(row["winner"]["sha"]),
        ),
    )


def render_report(data: dict[str, Any]) -> str:
    lines = [
        "# P6 search-v2 offline strategy comparison",
        "",
        f"Protocol SHA: `{data['protocol_sha']}`.",
        "",
        "The protocol was written before evaluation. Every row uses 504 logical DEV candidate-task "
        "evaluations, one round, the same frozen 168-task public DEV subset and existing search-v2 "
        "fixture. No sealed holdout was read or written.",
        "",
        "| Strategy | Seed | Decision | Selection delta | 95% CI | SHA | Records | Cost | Errors |",
        "|---|---:|---|---:|---|---|---:|---:|---:|",
    ]
    for row in data["rows"]:
        winner = row["winner"]
        delta = "-" if winner is None else f"{winner['selection_delta_pp']:+.2f} pp"
        ci = "-" if winner is None else str(tuple(winner["selection_ci95_pp"]))
        sha = "-" if winner is None else winner["sha"][:12]
        cost = row["cost"]
        lines.append(
            f"| {row['strategy']} | {row['seed']} | {row['decision']} | {delta} | {ci} | {sha} | "
            f"{cost['run_records']} | {cost['cost_units']:.4f} | {cost['errors']} |"
        )
    nominee = data["nominee"]
    lines += ["", "## Holdout status", ""]
    if nominee is None:
        lines.append("No finalist met the SELECTION gate. No sealed check is proposed.")
    else:
        winner = nominee["winner"]
        lines += [
            f"Nominated only: `{winner['sha']}` from {nominee['strategy']} seed {nominee['seed']}.",
            "No sealed check was run. A human must approve one existing release check before P6.3.",
        ]
    lines += [
        "",
        "## Limits",
        "",
        "This compares deterministic fixtures and logical evaluation units. "
        "Cost units are fixture-tool units, not API billing. Results do not establish live-model "
        "performance or publication readiness.",
        "",
    ]
    return "\n".join(lines)


def run_study(
    out: Path, harness: Harness, dev: Dataset, selection: Dataset, gate: GatePolicy
) -> dict[str, Any]:
    if not get_adapter(harness.manifest.adapter).deterministic:
        raise ValueError("P6 offline study requires a deterministic adapter")
    frozen = frozen_dev(dev)
    frozen_protocol = protocol(harness, frozen, selection, gate)
    preregistration = preregister(out, frozen_protocol)
    data: dict[str, Any] = {
        "protocol_sha": read_json(preregistration)["protocol_sha"],
        "protocol": frozen_protocol,
        "rows": [],
    }
    old_artifacts = os.environ.get("HEL_ARTIFACTS")
    try:
        for seed in SEEDS:
            for strategy in STRATEGIES:
                store = out / "stores" / f"{strategy.name}-seed-{seed}"
                os.environ["HEL_ARTIFACTS"] = str(store)
                result = evolve(
                    harness,
                    frozen,
                    selection,
                    HeuristicSearchProposer(),
                    gate,
                    max_rounds=ROUNDS,
                    count=strategy.candidates,
                    screening=strategy.screening(seed),
                    patience=1,
                )
                data["rows"].append(_row(result, store, strategy, seed))
    finally:
        if old_artifacts is None:
            os.environ.pop("HEL_ARTIFACTS", None)
        else:
            os.environ["HEL_ARTIFACTS"] = old_artifacts
    data["nominee"] = _nominee(data["rows"])
    write_json(out / "result.json", data)
    (out / "report.md").write_text(render_report(data))
    return data
