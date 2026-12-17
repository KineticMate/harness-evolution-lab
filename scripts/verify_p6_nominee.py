"""Recheck the frozen offline nominee on all public DEV and SELECTION tasks."""

import argparse
import os
from pathlib import Path

from hel.control.policy import load_gate
from hel.core.harness import load_harness
from hel.core.util import canonical_json, read_json, sha256_text, write_json
from hel.evaluation.compare import compare_paired
from hel.evaluation.datasets import load_dataset
from hel.evaluation.report import save
from hel.evolution.selection import constraint_violations, paired_decision
from hel.studies.p6_search_v2 import _nominee, frozen_dev, protocol


def verify(root: Path) -> None:
    frozen = read_json(root / "preregistration.json")
    study = read_json(root / "result.json")
    gate = load_gate()
    base = load_harness(Path("tests/fixtures/search-agent-v0.1.0"))
    dev = load_dataset("search-v2", "dev")
    selection = load_dataset("search-v2", "selection")
    plan = protocol(base, frozen_dev(dev), selection, gate)
    digest = sha256_text(canonical_json(plan))
    if (
        frozen != {"protocol": plan, "protocol_sha": digest}
        or study["protocol"] != plan
        or study["protocol_sha"] != digest
        or base.manifest.adapter != "search"
    ):
        raise ValueError("protocol or baseline drift")
    rows = study["rows"]
    for row, config in zip(rows, plan["strategies"], strict=True):
        if (
            row["strategy"] != config["name"]
            or row["seed"] != config["seed"]
            or row["screening"]["candidate_task_pairs"] != plan["candidate_task_budget_per_run"]
            or row["stop_reason"] != "one_round_complete"
        ):
            raise ValueError("incomplete or mismatched run")
    nominee = _nominee(rows)
    if not nominee or nominee != study["nominee"]:
        raise ValueError("no verified nominee")
    store = root / "stores" / f"{nominee['strategy']}-seed-{nominee['seed']}"
    os.environ["HEL_ARTIFACTS"] = str(store.resolve())
    sha = nominee["winner"]["sha"]
    candidate = load_harness(store / "harnesses" / sha)
    if candidate.sha != sha or candidate.manifest.adapter != "search":
        raise ValueError("candidate drift")
    decision = read_json(store / "rounds" / nominee["round_id"] / "decision.json")
    if decision["winner_sha"] != sha:
        raise ValueError("round winner mismatch")
    smoke = compare_paired(base, candidate, dev)
    paired = compare_paired(base, candidate, selection)
    reasons = constraint_violations(smoke, gate.selection)
    if smoke.delta_pp <= 0:
        reasons.append("no full DEV improvement")
    reasons.extend(paired_decision(paired, gate.selection)[1])
    if paired.delta_pp != nominee["winner"]["selection_delta_pp"]:
        reasons.append("selection delta mismatch")
    for result in (smoke, paired):
        save(result)
        print(result.dataset["split"], result.n_tasks, result.delta_pp, result.ci95_pp)
    write_json(
        root / "verification.json",
        dict(
            protocol_sha=digest,
            store=str(store),
            baseline=base.sha,
            candidate=sha,
            dev=smoke.experiment_id,
            selection=paired.experiment_id,
            reasons=reasons,
        ),
    )
    if reasons:
        raise ValueError(reasons)
    print("Eligible for a separate offline release check", sha, store)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    verify(parser.parse_args().study)
