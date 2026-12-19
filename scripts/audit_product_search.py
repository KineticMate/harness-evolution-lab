"""Exploratory post-lock audit of discarded policies on DEV only.

No controllers and no challenge data. Reuse an observed outcome only for the
same deterministic harness SHA and DEV task. Charge new executions separately.
"""

import argparse
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import load_harness
from hel.core.util import read_json, write_json
from hel.evaluation.datasets import load_dataset
from scripts.audit_p14b import require, verify_result
from scripts.p14b_eval import evaluate
from scripts.p14b_lab import CATALOG_DIR, SEEDS
from scripts.product_lab import ARMS
from scripts.run_p14b import CATALOG, DEV, digest, sha256_file


def audit(out):
    summary = read_json(out / "summary.json")
    lock = read_json(out / "locked.json")
    require(digest(lock) == summary["checkpoint_digest"], "expected frozen results")
    dev = load_dataset("search-v1", "dev")
    require(
        dev.checksum == DEV and sha256_file(CATALOG_DIR / "catalog.json") == CATALOG,
        "changed environment",
    )
    products = {p["id"] for p in read_json(CATALOG_DIR / "catalog.json")}
    scores = defaultdict(dict)
    configs = {}
    menus = {}
    for arm in ARMS:
        for seed in SEEDS:
            folder = out / arm / str(seed)
            records = read_json(folder / "attempts.json")
            menus[arm, seed] = records
            training = read_json(folder / "training.json")
            for path in (folder / "store").glob("*/*/harness.yaml"):
                h = load_harness(path.parent)
                configs[h.sha] = h
            for record in records:
                block = training[record["id"]]
                observed = [t for t in dev.tasks if t.id in block["scores"]]
                verify_result(block, observed, products)
                table = scores[record["sha"]]
                for task_id, passed in block["scores"].items():
                    require(table.setdefault(task_id, passed) == passed, "DEV disagreement")
    actual = []
    original = SearchAdapter.run

    def counted(self, task, harness, *args, **kwargs):
        actual.append((harness.sha, task.task_id))
        return original(self, task, harness, *args, **kwargs)

    known = sum(map(len, scores.values()))
    with patch.object(SearchAdapter, "run", counted):
        for sha, table in scores.items():
            missing = [t for t in dev.tasks if t.id not in table]
            if missing:
                block, _ = evaluate(configs[sha], missing, CATALOG_DIR, feedback=False)
                verify_result(block, missing, products)
                table.update(block["scores"])
            require(len(table) == len(dev.tasks), "incomplete DEV scores")
    require(
        len(actual) == len(set(actual)) == len(scores) * len(dev.tasks) - known,
        "unexpected diagnostic cost",
    )
    rows = []
    for row in lock:
        if not row["g"]:
            continue
        observed = menus[row["arm"], row["seed"]]
        available = {
            r["id"]: sum(scores[r["sha"]].values()) for r in observed if r["generation"] <= row["g"]
        }
        require(available[row["leader"]] == row["dev"], "leader score mismatch")
        rows.append(
            dict(
                arm=row["arm"],
                seed=row["seed"],
                g=row["g"],
                score=row["dev"],
                best=max(available.values()),
                missing=max(available.values()) - row["dev"],
            )
        )
    return dict(
        lock=digest(lock),
        unique_harnesses=len(scores),
        already_observed=known,
        diagnostic_calls=len(actual),
        actual_digest=digest(actual),
        checkpoints=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    folder = parser.parse_args().out
    result = audit(folder)
    write_json(folder / "discarded.json", result)
    print("New diagnostic executions", result["diagnostic_calls"])
    print("Misses", [r for r in result["checkpoints"] if r["missing"]])
