"""Recount physical P14.2c calls from disk and rescore without any search runs."""

import argparse
from pathlib import Path

from hel.core.util import read_json, read_jsonl
from hel.evaluation.datasets import load_dataset
from scripts.audit_p14b import require, verify_result
from scripts.p14b_fresh import build
from scripts.p14b_lab import CATALOG_DIR, SEEDS
from scripts.run_p14b import digest
from scripts.run_p14c import ENGINES, summarize


def audit(out):
    result = read_json(out / "summary.json")
    protocol = read_json(out / "protocol.json")
    require(result["protocol"] == digest(protocol), "protocol drift")
    train = load_dataset("search-v1", "dev").tasks
    catalog = read_json(CATALOG_DIR / "catalog.json")
    test = build(catalog)
    products = {p["id"] for p in catalog}
    tasks = {t.id: t for t in train}
    require(digest([t.model_dump() for t in test]) == protocol["test"], "challenge drift")
    rows = read_jsonl(out / "checkpoints.jsonl")
    locked = read_json(out / "locked.json")
    require(digest(locked) == result["lock"] and len(locked) == len(rows) == 120, "bad lock")
    for row, ref in zip(rows, locked, strict=True):
        require(all(row[k] == v for k, v in ref.items()), "changed checkpoint")
    trials = read_json(out / "trials.json")
    require(
        len(trials) == 20
        and {(t["engine"], t["seed"]) for t in trials} == {(e, s) for e in ENGINES for s in SEEDS},
        "incomplete design",
    )
    total = 0
    for trial in trials:
        arm, seed = trial["engine"], trial["seed"]
        folder = out / arm / str(seed)
        actual = read_jsonl(folder / "actual.jsonl")
        require(digest(actual) == trial["counter_sha256"], "counter drift")
        history = read_json(folder / "attempts.json")
        blocks = read_json(folder / "training.json")
        require(len(history) == len(blocks) == 16, "wrong candidate count")
        expected = set()
        for attempt in history:
            block = blocks[attempt["id"]]
            ids = block["scores"]
            verify_result(block, [tasks[k] for k in ids], products)
            expected.update((attempt["sha"], k) for k in ids)
        checkpoints = [r for r in rows if r["engine"] == arm and r["seed"] == seed]
        require([r["executions"] for r in checkpoints] == trial["executions"], "generation drift")
        require(
            {tuple(r) for r in actual} == expected
            and len(actual) == len(expected) == trial["actual"] == sum(trial["executions"]),
            "missing or duplicate executions",
        )
        for r in checkpoints:
            require(r["dev"] == blocks[r["id"]], "changed DEV result")
        total += len(actual)
    require(
        total == result["dev"] and result["external"] == len(rows) * len(test), "incorrect total"
    )
    for k, v in summarize(rows, train, test).items():
        require(result[k] == v, "metrics mismatch")
    return {"training": total, "external": result["external"], "saved": 4 * 9360 - total}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    print(audit(parser.parse_args().out))
