"""Audit the recorded P14.2b study without executing a controller, model or task."""

import argparse
from collections import Counter
from pathlib import Path

from hel.core.util import read_json, read_jsonl, write_json
from hel.evaluation.datasets import load_dataset
from scripts.p14b_fresh import build
from scripts.p14b_lab import ARMS, CATALOG_DIR, SEEDS
from scripts.p14b_metrics import summarize
from scripts.run_p14b import digest, metric_rows, validate_sets

PIN = "1f6a10880625df559754f4a172f2ada1584d4f3cf3dae1c967dbc3943317300e"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_result(data, tasks, products):
    require(digest(data["rankings"]) == data["rankings_sha256"], "ranking hash mismatch")
    require(set(data["rankings"]) == {t.id for t in tasks}, "invalid exposure")
    expected = {}
    hits = 0
    for task in tasks:
        ranking = data["rankings"][task.id]
        ids = set(ranking)
        require(len(ids) == len(ranking) <= 5 and ids <= products, "invalid ranking")
        forbidden = len(ids.intersection(task.forbidden))
        hits += forbidden
        recall = sum(bool(ids.intersection(g)) for g in task.relevant_groups) / min(
            5, len(task.relevant_groups)
        )
        expected[task.id] = int(recall + 1e-9 >= task.pass_threshold and not forbidden)
    require(
        expected == data["scores"] and hits == data["forbidden_hits"],
        "independent rescoring failed",
    )


def audit(out):
    manifest = read_json(out / "protocol.json")
    journal = read_json(out / "journal.json")
    require(digest(manifest) == PIN == journal["protocol_sha256"], "wrong study")
    require(
        journal["status"] == "complete" and journal["usd"] == 0 and journal["retries"] == 0,
        "incomplete study",
    )
    catalog = read_json(CATALOG_DIR / "catalog.json")
    products = {p["id"] for p in catalog}
    fresh = build(catalog)
    train = load_dataset("search-v1", "dev")
    require(train.checksum == manifest["training_sha256"], "changed training data")
    require(
        digest([t.model_dump() for t in fresh])
        == manifest["fresh_sha256"]
        == digest(read_jsonl(out / "fresh.jsonl")),
        "changed challenge",
    )
    validate_sets(train.tasks, fresh)
    lock = read_json(out / "locked.json")
    rows = read_jsonl(out / "checkpoints.jsonl")
    require(
        digest(lock) == journal["locked_sha256"] and len(lock) == len(rows) == 90, "invalid lock"
    )
    trials = read_json(out / "trials.json")
    require(
        len(trials) == 15
        and {(t["engine"], t["seed"]) for t in trials} == {(e, s) for e in ARMS for s in SEEDS},
        "incomplete design",
    )
    checkpoints = {(r["engine"], r["seed"], r["generation"]): r for r in rows}
    for ref, row in zip(lock, rows, strict=True):
        require(all(row[k] == v for k, v in ref.items()), "changed incumbent")
        verify_result(row["fresh"], fresh, products)
    for trial in trials:
        engine, seed = trial["engine"], trial["seed"]
        folder = out / engine / str(seed)
        attempts = trial["attempts"]
        require(attempts == read_json(folder / "attempts.json"), "attempt history drift")
        require(
            Counter(a["generation"] for a in attempts) == {0: 1, 1: 3, 2: 3, 3: 3, 4: 3, 5: 3},
            "budget mismatch",
        )
        require(len({a["policy_sha256"] for a in attempts}) == 16, "duplicate configuration")
        blocks = read_json(folder / "training.json")
        by_id = {}
        for attempt in attempts:
            key = attempt["id"]
            require(key not in by_id, "duplicate id")
            if key != "base":
                require(
                    attempt["action"] in attempt["available"]
                    and by_id[attempt["parent"]]["generation"] < attempt["generation"],
                    "bad candidate ancestry or action",
                )
            by_id[key] = attempt
            block = blocks[key]
            verify_result(block, train.tasks, products)
            require(
                sum(block["scores"].values()) == attempt["passes"]
                and all(block[k] == attempt[k] for k in ("calls", "cost_units", "rankings_sha256")),
                "bad DEV receipt",
            )
        require(trial["champions"] == read_json(folder / "champions.json"), "changed champion")
        for generation, key in enumerate(trial["champions"]):
            row = checkpoints[engine, seed, generation]
            require(
                key == row["id"]
                and row["dev"] == blocks[key]
                and by_id[key]["sha"] == row["sha"]
                and by_id[key]["generation"] <= generation
                and by_id[key]["observed_tasks"] == 117,
                "unobserved or mismatched champion",
            )
            require(
                row["fresh"] == read_json(folder / f"fresh-{generation}.json"), "challenge drift"
            )
        if engine == "gear":
            meta = read_json(folder / "controller.json")
            require(
                meta["evaluations_used"] == sum(a["observed_tasks"] for a in attempts),
                "GEPA evidence mismatch",
            )
    require(
        summarize(metric_rows(rows), train.tasks, fresh) == read_json(out / "summary.json"),
        "metrics drift",
    )
    return {
        "protocol_sha256": PIN,
        "dev_rescored": len(trials) * 16 * len(train.tasks),
        "fresh_rescored": len(lock) * len(fresh),
        "locked_checkpoints": len(lock),
        "trials": len(trials),
        "status": "verified",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    result = audit(args.out)
    write_json(args.out / "audit.json", result)
    print(result)
