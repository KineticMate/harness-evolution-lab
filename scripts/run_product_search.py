"""Freeze, run or audit an offline comparison with blinded Product Search scoring."""

import argparse
import csv
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from hel.adapters.search.agent import SearchAdapter
from hel.core.types import Task
from hel.core.util import read_json, read_jsonl, sha256_file, write_json, write_jsonl
from hel.evaluation.datasets import load_dataset
from scripts.audit_p14b import require, verify_result
from scripts.p14_runtime import REPO
from scripts.p14b_eval import evaluate
from scripts.p14b_fresh import build
from scripts.p14b_lab import CATALOG_DIR, GEAR, SEEDS
from scripts.product_lab import ARMS, CAP, TIE_PAIRS, stage_product, train_trial
from scripts.product_summary import summarize
from scripts.run_p14b import (
    CATALOG,
    DEV,
    HARNESS,
    HARNESS_SHA,
    digest,
    label_signature,
    tree_sha256,
)

STUDY = REPO / "docs/research/product-search"
QUERIES = STUDY / "queries.json"


def freeze():
    dev = load_dataset("search-v1", "dev")
    require(dev.checksum == DEV, "DEV drift")
    require(sha256_file(CATALOG_DIR / "catalog.json") == CATALOG, "catalog drift")
    require(tree_sha256(REPO / HARNESS) == HARNESS_SHA, "baseline drift")
    sources = [
        *sorted((REPO / "hel").rglob("*.py")),
        *sorted((REPO / "scripts").glob("*p14*.py")),
        *sorted((REPO / "scripts").glob("product_*.py")),
        Path(__file__).resolve(),
        STUDY / "method.md",
    ]
    return dev, dict(
        training=DEV,
        catalog=CATALOG,
        baseline=HARNESS_SHA,
        challenge=sha256_file(QUERIES),
        sources={str(f.relative_to(REPO)): sha256_file(f) for f in sources},
        seeds=list(SEEDS),
        arms=list(ARMS),
        cap=CAP,
        tie_pairs=TIE_PAIRS,
        gear=GEAR,
        usd=0,
    )


def challenge(dev, frozen, *, queries=QUERIES):
    require(sha256_file(queries) == frozen["challenge"], "query drift")
    tasks = [Task.model_validate(t) for t in read_json(queries)]
    catalog = read_json(CATALOG_DIR / "catalog.json")
    known = dev.tasks + build(catalog)
    families = Counter(t.family_id for t in tasks)
    require(len(families) >= 30 and set(families.values()) == {2}, "family drift")
    require(len({t.id for t in tasks}) == len(tasks), "duplicate task")
    for key in (
        lambda t: t.id,
        lambda t: t.family_id,
        lambda t: t.query.strip().casefold(),
        label_signature,
    ):
        require(not set(map(key, known)).intersection(map(key, tasks)), "prior query overlap")
    return tasks, {product["id"] for product in catalog}


def validate_lock(lock, receipts, *, n=117, cap=CAP):
    expected = {(arm, seed) for arm in ARMS for seed in SEEDS}
    require(
        len(receipts) == len(expected) and {(r["arm"], r["seed"]) for r in receipts} == expected,
        "incomplete trials",
    )
    indexed = {(r["arm"], r["seed"], r["g"]): r for r in lock}
    require(len(indexed) == len(lock) == len(expected) * 6, "incomplete checkpoints")
    require(len({r["sha"] for r in lock if r["g"] == 0}) == 1, "initial harness mismatch")
    for trial in receipts:
        arm, seed = trial["arm"], trial["seed"]
        counts = trial["executions"]
        require(
            len(counts) == 6 and counts[0] == n and sum(counts) == trial["actual"] <= cap,
            "invalid allocation",
        )
        if arm == "fixed":
            require(counts == [n] * 3 + [0] * 3, "fixed costs changed")
        if arm == "current":
            require(counts == [n] + [n + n // 5 + n // 2] * 5, "current costs changed")
        for g, charge in enumerate(counts):
            row = indexed[arm, seed, g]
            require(
                charge >= 0 and row["charge"] == charge and row["calls"] == sum(counts[: g + 1]),
                "invalid training count",
            )
            if not charge:
                require(
                    row["sha"] == indexed[arm, seed, g - 1]["sha"]
                    and row["decision"] == "carry"
                    and not any(counts[g:]),
                    "invalid stop",
                )


def grade(row, block, tasks, products):
    verify_result(block, tasks, products)
    return dict(
        arm=row["arm"],
        seed=row["seed"],
        g=row["g"],
        calls=row["calls"],
        scores=block["scores"],
        families={t.id: t.family_id for t in tasks},
        forbidden={
            t.id: int(bool(set(block["rankings"][t.id]).intersection(t.forbidden))) for t in tasks
        },
    )


def score(out, lock, leaders, tasks, products, *, observe=None):
    actual = Counter()
    original = SearchAdapter.run

    def counted(self, task, harness, *args, **kwargs):
        actual[task.task_id] += 1
        output = original(self, task, harness, *args, **kwargs)
        if observe is not None:
            observe(len(blocks), task.task_id, args[1].ordered())
        return output

    blocks = []
    with patch.object(SearchAdapter, "run", counted):
        for row, h in zip(lock, leaders, strict=True):
            require(h.sha == row["sha"], "checkpoint drift")
            block, _ = evaluate(h, tasks, CATALOG_DIR, feedback=False)
            verify_result(block, tasks, products)
            blocks.append(
                dict(
                    sha=h.sha,
                    **{
                        k: block[k]
                        for k in ("rankings", "scores", "forbidden_hits", "rankings_sha256")
                    },
                )
            )
    require(actual == {t.id: len(lock) for t in tasks}, "validation exposure drift")
    write_jsonl(out / "grades.jsonl", blocks)
    return blocks


def report(out, lock, trials, blocks, tasks, products, protocol, *, n=117, cap=CAP):
    validate_lock(lock, trials, n=n, cap=cap)
    rows = []
    rankings = {}
    for row, block in zip(lock, blocks, strict=True):
        require(row["sha"] == block["sha"], "checkpoint identity mismatch")
        require(
            rankings.setdefault(row["sha"], block["rankings_sha256"]) == block["rankings_sha256"],
            "inconsistent deterministic outputs",
        )
        rows.append(grade(row, block, tasks, products))
    result = summarize(rows)
    result.update(
        training_calls=sum(t["actual"] for t in trials),
        test_calls=len(tasks) * len(lock),
        checkpoint_digest=digest(lock),
        protocol=digest(protocol),
        usd=0,
    )
    return result


def audit(out):
    dev, protocol = freeze()
    require(protocol == read_json(out / "protocol.json"), "protocol drift")
    tasks, products = challenge(dev, protocol)
    trials = read_json(out / "trials.json")
    lock = read_json(out / "locked.json")
    blocks = read_jsonl(out / "grades.jsonl")
    audit_training(out, dev, trials, lock, products)
    result = report(out, lock, trials, blocks, tasks, products, protocol)
    require(result == read_json(out / "summary.json"), "inconsistent summary")
    print("Verified counters, locked checkpoints, independent rescoring and paired statistics.")


def audit_training(out, dev, trials, lock, products):
    for trial in trials:
        path = out / trial["arm"] / str(trial["seed"])
        calls = read_jsonl(path / "actual.jsonl")
        require(
            digest(calls) == trial["counter_sha256"]
            and len({tuple(c) for c in calls}) == len(calls) == trial["actual"],
            "counter drift",
        )
        require({c[1] for c in calls} == {t.id for t in dev.tasks}, "unexpected DEV task")
        champions = read_json(path / "champions.json")
        train = read_json(path / "training.json")
        ids = {r["id"]: r["sha"] for r in read_json(path / "attempts.json")}
        require(
            {(ids[key], task) for key, b in train.items() for task in b["scores"]}
            == set(map(tuple, calls)),
            "training coverage drift",
        )
        for row in lock:
            if row["arm"] == trial["arm"] and row["seed"] == trial["seed"]:
                key = champions[row["g"]]
                require(ids[key] == row["sha"] and key == row["leader"], "incorrect leader")
                verify_result(train[key], dev.tasks, products)
                require(sum(train[key]["scores"].values()) == row["dev"], "DEV score drift")


def run(gear, out, pin):
    dev, protocol = freeze()
    require(pin == digest(protocol), "expected frozen protocol digest")
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "protocol.json", protocol)
    lock, leaders, trials = [], [], []
    with tempfile.TemporaryDirectory(dir=out) as folder:
        code = stage_product(gear, Path(folder).resolve())
        for n, seed in enumerate(SEEDS):
            i = n % len(ARMS)
            for arm in ARMS[i:] + ARMS[:i]:
                rows, configs, receipt = train_trial(out, code, arm, seed, dev)
                lock.extend(rows)
                leaders.extend(configs)
                trials.append(receipt)
                write_json(out / "trials.json", trials)
                print(arm, seed, receipt["actual"], receipt["stop"], flush=True)
    validate_lock(lock, trials)
    write_json(out / "locked.json", lock)
    print("LOCK", digest(lock), flush=True)
    require(freeze()[1] == protocol, "source drift")
    tasks, products = challenge(dev, protocol)
    blocks = score(out, lock, leaders, tasks, products)
    require(read_json(out / "locked.json") == lock, "checkpoint drift")
    summary = report(out, lock, trials, blocks, tasks, products, protocol)
    write_json(out / "summary.json", summary)
    with (out / "results.csv").open("w") as f:
        writer = csv.DictWriter(
            f, fieldnames=[*lock[0], "test_passes", "test_size", "forbidden_hits"]
        )
        writer.writeheader()
        for row, block in zip(lock, blocks, strict=True):
            writer.writerow(
                dict(
                    **row,
                    test_passes=sum(block["scores"].values()),
                    test_size=len(tasks),
                    forbidden_hits=block["forbidden_hits"],
                )
            )
    print("Training", summary["training_calls"], "Validation", summary["test_calls"], "USD 0")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gear", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--pin")
    parser.add_argument("--audit", type=Path)
    args = parser.parse_args()
    if args.audit:
        audit(args.audit)
    elif not args.pin:
        print(digest(freeze()[1]))
    elif args.gear and args.out:
        run(args.gear, args.out.resolve(), args.pin)
    else:
        parser.error("--pin requires --gear and a new --out")


if __name__ == "__main__":
    main()
