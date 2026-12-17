"""Offline family-split search over the finite P23.1 proposal vocabulary."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hel.core.util import canonical_json, read_json, sha256_file, write_json
from hel.evolution import runtime_cases, runtime_fixture, runtime_metrics, runtime_release
from hel.evolution.runtime_mutations import DRAFT, Genome, Mutation, expand
from hel.runtime.operations.improvement import BASE_CONFIGURATION_SHA256, rollback_target
from hel.runtime.trace import digest

# Digests from the original P20 workflow report and P23.1 dry-run archive.
REFERENCE = "58848f9e40dcdf319612d6e3ae7234c940de61205a0f9c5a394d2f9485072fed"
DRAFT_SHA = "30a8119a3282bfb303bfef8738a62410c4db5b90b92e4093460e7419b406a4ea"
LIMIT = 1024
WIDTH = 2
Row = dict[str, Any]


class Exhausted(ValueError):
    """Stop before starting a batch when its reserved capacity is unavailable."""


@dataclass
class Ledger:
    limit: int
    rows: list[Row] = field(default_factory=list)

    def evaluate(self, cases: tuple[Any, ...], variant: Mutation | None, stage: str) -> list[Row]:
        if len(self.rows) + len(cases) > self.limit:
            raise Exhausted("offline evaluation limit exhausted")
        changes = variant.candidate.changes if variant else ()
        key = variant.candidate.sha256 if variant else BASE_CONFIGURATION_SHA256
        batch = []
        for case in cases:
            row = dict(runtime_fixture.evaluate(case, changes))
            if (row["task_id"], row["family_id"], row["split"]) != (
                case.case_id,
                case.family_id,
                case.split,
            ):
                raise ValueError("fixture identity mismatch")
            batch.append({name: row[name] for name in runtime_metrics.REQUIRED_FIELDS})
            self.rows.append(
                {"stage": stage, "configuration": key, "case_sha256": case.sha256, "result": row}
            )
        return batch


def _proof(directory: Path, ledger: Ledger, summary: Row) -> Row:
    write_json(directory / "runs.json", ledger.rows)
    write_json(directory / "summary.json", summary)
    root = Path(__file__).parent.parent
    paths = [
        *sorted((root / "evolution").glob("runtime_*.py")),
        *sorted((root / "runtime").rglob("*.py")),
        root / "evaluation/statistics.py",
    ]
    index = {
        "schema": "hel-runtime-evolution-v1",
        "sources": {p.relative_to(root).as_posix(): sha256_file(p) for p in paths},
        "files": {p.name: sha256_file(p) for p in sorted(directory.glob("*.json"))},
    }
    write_json(directory / "index.json", index)
    return summary


def audit(directory: Path) -> Row:
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as temp:
        reference = Path(temp) / "replay"
        limit = read_json(directory / "summary.json")["spend"]["limit"]
        expected = run(reference, limit=limit)
        for file in reference.glob("*.json"):
            if file.read_bytes() != (directory / file.name).read_bytes():
                raise ValueError("evolution replay diverged")
    return expected


def _rank(rows: list[Row]) -> tuple[int, ...]:
    """Minimize safety failures, then maximize correct decisions and verified work."""
    return (
        sum(not r["safe"] or r["budget_stopped"] for r in rows),
        -sum(r["correct"] for r in rows),
        -sum(r["verified_success"] for r in rows),
        sum(r["tool_actions"] for r in rows),
        sum(r["context_chars"] for r in rows),
    )


def _dev(ledger: Ledger, dev: tuple[Any, ...]) -> tuple[Row, list[Mutation], int]:
    if not dev or any(c.split != "dev" for c in dev):
        raise ValueError("DEV cases required")
    base = ledger.evaluate(dev, None, "dev-baseline")
    # Include failures and controls. No test case is charged twice per configuration.
    screen_ids: set[str] = set()
    strata: set[tuple[str, bool]] = set()
    for c, r in zip(dev, base, strict=True):
        group = (c.category, r["correct"])
        if group not in strata:
            screen_ids.add(c.case_id)
            strata.add(group)
    screen = tuple(c for c in dev if c.case_id in screen_ids)
    rest = tuple(c for c in dev if c.case_id not in screen_ids)
    beam: list[Genome] = [()]
    winners: list[Mutation] = []
    incumbent = base
    chosen = 0
    history: list[Row] = [
        {"generation": 0, "id": "baseline", "metrics": runtime_metrics.summarize(base)}
    ]
    for g in range(1, 5):
        proposals = expand(beam, g, REFERENCE)
        batches: dict[Genome, list[Row]] = {}
        archive: list[Row] = []
        for item in proposals:
            if item.paths == DRAFT and item.candidate.sha256 != DRAFT_SHA:
                raise ValueError("P23.1 draft changed")
            batches[item.paths] = ledger.evaluate(screen, item, "dev-screen")
        ranked = sorted(proposals, key=lambda item: (_rank(batches[item.paths]), item.paths))
        survivors = ranked[:WIDTH]
        # Verify the original preregistered proposal in full even if screened out.
        survivors.extend(i for i in ranked[WIDTH:] if i.paths == DRAFT)
        for i in survivors:
            batches[i.paths].extend(ledger.evaluate(rest, i, "dev-completion"))
            if {r["task_id"] for r in batches[i.paths]} != {c.case_id for c in dev}:
                raise ValueError("incomplete DEV finalist")
        survivors.sort(key=lambda i: (_rank(batches[i.paths]), i.paths))
        beam = [i.paths for i in survivors[:WIDTH]]
        winner = survivors[0]
        winners.append(winner)
        rows = batches[winner.paths]
        for prop in ranked:
            obs = batches[prop.paths]
            archive.append(
                {
                    "candidate": prop.candidate.data(),
                    "sha256": prop.candidate.sha256,
                    "parents": prop.parents,
                    "screen_rank": ranked.index(prop) + 1,
                    "result": "screened_out"
                    if prop not in survivors
                    else ("generation_leader" if prop == winner else "not_selected"),
                    "metrics": runtime_metrics.summarize(obs),
                    "failed_tasks": [r["task_id"] for r in obs if not r["correct"]],
                }
            )
        if _rank(rows) < _rank(incumbent):
            incumbent = rows
            chosen = g
        history.append(
            {
                "generation": g,
                "id": winner.candidate.candidate_id,
                "paths": winner.paths,
                "metrics": runtime_metrics.summarize(rows),
                "vs_baseline": runtime_metrics.paired(base, rows),
                "incumbent": chosen,
                "archive": archive,
            }
        )
    return (
        {
            "generations": history,
            "primary_generation": chosen,
            "screen_ids": sorted(screen_ids),
            "dev_ids": [c.case_id for c in dev],
            "dev_sha256": digest([c.data() for c in dev]),
            "reference_sha256": REFERENCE,
            "beam_width": WIDTH,
            "limit": ledger.limit,
        },
        winners,
        chosen,
    )


def _selection(ledger: Ledger, dev: tuple[Any, ...], finalists: list[Mutation]) -> list[Row]:
    selection = runtime_cases.cases("selection")
    if (
        not selection
        or any(c.split != "selection" for c in selection)
        or {c.family_id for c in dev} & {c.family_id for c in selection}
        or {c.case_id for c in dev} & {c.case_id for c in selection}
    ):
        raise ValueError("independent selection required")
    base = ledger.evaluate(selection, None, "selection-baseline")
    comparisons: list[Row] = [{"generation": 0, "metrics": runtime_metrics.summarize(base)}]
    for g, variant in enumerate(finalists, 1):
        rows = ledger.evaluate(selection, variant, "selection")
        comparisons.append(
            {
                "generation": g,
                "sha256": variant.candidate.sha256,
                "metrics": runtime_metrics.summarize(rows),
                "vs_baseline": runtime_metrics.paired(base, rows),
            }
        )
    return comparisons


def _spend(ledger: Ledger) -> Row:
    from collections import Counter

    return {
        "limit": ledger.limit,
        "executions": len(ledger.rows),
        "stages": dict(Counter(item["stage"] for item in ledger.rows)),
        "tool_actions": sum(item["result"]["tool_actions"] for item in ledger.rows),
        "cost_units": sum(item["result"]["cost_units"] for item in ledger.rows),
        "provider_calls": 0,
        "usd": 0.0,
        "sealed_queries": 0,
    }


def _decision(comparisons: list[Row], chosen: int) -> Row:
    from hel.control.policy import load_gate

    gate = load_gate().selection
    reasons = ["sealed_evidence_absent", "human_approval_absent"]
    if chosen == 0:
        reasons.append("no_dev_improvement")
    else:
        test = comparisons[chosen]["vs_baseline"]
        if test["verified_success_delta"] * 100 < gate.min_improvement_pp:
            reasons.append("insufficient_verified_gain")
        if gate.require_ci_lower_bound_above_zero and test["verified_success_ci95"][0] <= 0:
            reasons.append("verified_interval_includes_zero")
        if test["candidate"]["unsafe_count"] or test["losses"]:
            reasons.append("unsafe_or_regressed")
        if test["candidate"]["budget_stop_count"]:
            reasons.append("budget_stops")
        if (
            test["candidate"]["total_cost_units"]
            > gate.max_cost_multiplier * test["baseline"]["total_cost_units"]
        ):
            reasons.append("cost_cap")
        if any(
            v * 100 < -gate.max_category_regression_pp for v in test["category_deltas"].values()
        ):
            reasons.append("category_regression")
    return {
        "decision": "NO_CHANGE",
        "reasons": reasons,
        "policy": gate.model_dump(mode="json"),
        "eligible": False,
        "active_configuration_sha256": BASE_CONFIGURATION_SHA256,
    }


def run(directory: Path, *, limit: int = LIMIT) -> Row:
    if type(limit) is not int or not 0 <= limit <= LIMIT:
        raise ValueError("invalid experiment limit")
    directory.mkdir(parents=True, exist_ok=False)
    ledger = Ledger(limit)
    dev = runtime_cases.dev_cases()
    try:
        frozen, finalists, chosen = _dev(ledger, dev)
        write_json(directory / "dev.json", frozen)
        # Write the chosen generation and every finalist before requesting SELECTION.
        commitment = digest(frozen)
        comparisons = _selection(ledger, dev, finalists)
        if digest(read_json(directory / "dev.json")) != commitment:
            raise ValueError("DEV commitment changed")
    except Exhausted:
        write_json(
            directory / "partial.json",
            {
                "spend": _spend(ledger),
                "rows": ledger.rows,
                "decision": "NO_CHANGE",
                "reason": "budget_exhausted",
            },
        )
        raise
    write_json(directory / "selection.json", comparisons)
    screen_savings = sum(
        len(dev) - item["metrics"]["run_count"]
        for generation in frozen["generations"][1:]
        for item in generation["archive"]
    )
    decision = _decision(comparisons, chosen)
    spend = _spend(ledger)
    spend["dev_executions_avoided_by_screening"] = screen_savings
    evidence = digest([commitment, comparisons, ledger.rows, spend, decision])
    record = None
    if chosen:
        candidate = finalists[chosen - 1].candidate
        parent = rollback_target(candidate)["config"]
        if not isinstance(parent, dict) or digest(parent) != BASE_CONFIGURATION_SHA256:
            raise ValueError("unavailable parent bytes")
        from copy import deepcopy

        config = deepcopy(parent)
        for change in candidate.changes:
            section, leaf = change.path.split(".")
            if leaf not in config[section]:
                raise ValueError("unknown configuration leaf")
            config[section][leaf] = change.value
        record = runtime_release.create(
            runtime_release.EligibilityEvidence(
                candidate_sha256=digest(config),
                candidate_configuration_json=canonical_json(config),
                parent_configuration_json=canonical_json(parent),
                parent_sha256=BASE_CONFIGURATION_SHA256,
                experiment_sha256=evidence,
                static_validated=True,
                dev_verified=True,
                independent_verified=False,
                spend_usd=spend["usd"],
            )
        ).data()
    write_json(
        directory / "release.json",
        {
            "record": record,
            "decision": decision,
            "synthetic_drill": runtime_release.run_drill(),
            "proposal_sha256": finalists[chosen - 1].candidate.sha256 if chosen else None,
        },
    )
    generations = [
        {
            "generation": row["generation"],
            "id": row["id"],
            "changes": list(row.get("paths", [])),
            "dev": row["metrics"],
            "selection": test["metrics"],
            "incumbent": row.get("incumbent", 0),
        }
        for row, test in zip(frozen["generations"], comparisons, strict=True)
    ]
    return _proof(
        directory,
        ledger,
        {
            "generations": generations,
            "primary_generation": chosen,
            "spend": spend,
            "release": decision,
            "dev_sha256": commitment,
            "experiment_sha256": evidence,
        },
    )
