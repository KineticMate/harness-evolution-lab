"""Measure actual P14.2c task executions, including partial candidates."""

import argparse
import csv
import os
import shutil
import signal
import tempfile
from collections import Counter
from itertools import combinations
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from hel.adapters.search.agent import SearchAdapter
from hel.core.util import read_json, sha256_file, write_json, write_jsonl
from scripts.audit_p14b import PIN, verify_result
from scripts.p14b_eval import evaluate
from scripts.p14b_lab import CATALOG_DIR, REPO, SEEDS
from scripts.p14b_metrics import _comparison, _generation
from scripts.p14c_lab import LazyLab
from scripts.run_p14b import digest, prepare, timeout

ENGINES = ("hel", "hybrid", "gear", "random")


def stage_worker(code):
    """Install the lazy worker after staging pinned upstream sources."""
    worker = code / "scripts/p14_worker.py"
    worker.rename(code / "scripts/p14b_worker.py")
    shutil.copyfile(REPO / "scripts/p14c_worker.py", worker)
    shutil.copyfile(REPO / "scripts/p14c_hybrid.py", code / "scripts/p14c_hybrid.py")


def freeze(gear, temp):
    train, test, code, old = prepare(gear, temp)
    if digest(old) != PIN:
        raise ValueError("P14.2b protocol drift")
    stage_worker(code)
    sources = [
        *sorted((REPO / "scripts").glob("p14c_*.py")),
        Path(__file__).resolve(),
        REPO / "scripts/audit_p14b.py",
    ]
    protocol = {
        "parent": PIN,
        "seeds": SEEDS,
        "engines": ENGINES,
        "test": old["fresh_sha256"],
        "generations": 5,
        "width": 3,
        "usd": 0,
        "limit_seconds": 1800,
        "endpoint": "G5 challenge passes and actual SearchAdapter.run calls relative to full HEL",
        "checkpoint_charge": 50,
        "sources": {p.name: sha256_file(p) for p in sources},
    }
    return train, test, code, protocol


def trial(out, code, arm, seed, tasks):
    folder = out / arm / str(seed)
    folder.mkdir(parents=True)
    os.environ["HEL_ARTIFACTS"] = str(folder / "store")
    started = monotonic()
    actual = []
    original = SearchAdapter.run

    def counted(self, task, harness, *args, **kwargs):
        actual.append((harness.sha, task.task_id))
        return original(self, task, harness, *args, **kwargs)

    with patch.object(SearchAdapter, "run", counted):
        lab = LazyLab(arm, seed, tasks, folder)
        leaders = lab.search(code, code.parent / f"{arm}-{seed}")
    expected = {(lab.harnesses[key].sha, k) for key, ids in lab.disclosed.items() for k in ids}
    if (
        set(actual) != expected
        or len(actual) != len(expected)
        or sum(lab.executions) != len(actual)
    ):
        raise ValueError("task counter mismatch")
    if arm in ("hel", "random") and lab.executions != [117] + [351] * 5:
        raise ValueError("incomplete full control")
    if arm == "gear" and read_json(folder / "controller.json")["evaluations_used"] != len(actual):
        raise ValueError("GEPA scope mismatch")
    write_jsonl(folder / "actual.jsonl", actual)
    by_key = {r["id"]: r for r in lab.history}
    rows = []
    for generation, (key, h) in enumerate(zip(lab.champions, leaders, strict=True)):
        previous = lab.champions[generation - 1]
        rows.append(
            {
                "engine": arm,
                "seed": seed,
                "generation": generation,
                "id": key,
                "sha": h.sha,
                "action": (
                    "baseline"
                    if not generation
                    else "retain"
                    if previous == key
                    else by_key[key]["action"]
                ),
                "executions": lab.executions[generation],
                "dev": lab.blocks[key],
            }
        )
    receipt = {
        "engine": arm,
        "seed": seed,
        "seconds": monotonic() - started,
        "actual": len(actual),
        "counter_sha256": digest(actual),
        "executions": lab.executions,
        "catalog_calls": sum(b["calls"] for b in lab.blocks.values()),
        "cost_units": round(sum(b["cost_units"] for b in lab.blocks.values()), 6),
    }
    print(arm, seed, len(actual), flush=True)
    return rows, leaders, receipt


def summarize(rows, train, test):
    index = {(r["engine"], r["seed"], r["generation"]): r for r in rows}
    keys = {(e, s, g) for e in ENGINES for s in SEEDS for g in range(6)}
    if set(index) != keys or len(rows) != len(keys):
        raise ValueError("unmatched checkpoint")
    totals = {}
    comparisons = {}
    products = {p["id"] for p in read_json(CATALOG_DIR / "catalog.json")}
    for split, tasks in (("dev", train), ("fresh", test)):
        for row in rows:
            verify_result(row[split], tasks, products)
        if len({r[split]["rankings_sha256"] for r in rows if r["generation"] == 0}) != 1:
            raise ValueError("unmatched starting state")
        by_id = {t.id: t for t in tasks}
        comparisons[split] = {
            f"{a}-{b}": _comparison(index, a, b, split, by_id) for a, b in combinations(ENGINES, 2)
        }
        for e in ENGINES:
            count = sum(r["executions"] for r in rows if r["engine"] == e)
            totals.setdefault(
                e, {"training": count, "saved": 9360 - count, "with_test": count + 1500}
            )
            totals[e][split] = [_generation(index, e, g, split, by_id) for g in range(6)]
    return {"totals": totals, "paired": comparisons}


def run(gear, out, pin):
    start = monotonic()
    with tempfile.TemporaryDirectory() as d:
        train, test, code, protocol = freeze(gear, Path(d).resolve())
        if pin is None:
            print(digest(protocol))
            return
        if not out or digest(protocol) != pin:
            raise ValueError("frozen hash and new output required")
        out = out.resolve()
        out.mkdir(parents=True, exist_ok=False)
        write_json(out / "protocol.json", protocol)
        rows, leaders, trials = [], [], []
        for n, seed in enumerate(SEEDS):
            i = n % 4
            for arm in ENGINES[i:] + ENGINES[:i]:
                checkpoints, configs, receipt = trial(out, code, arm, seed, train)
                rows.extend(checkpoints)
                leaders.extend(configs)
                trials.append(receipt)
                write_json(out / "trials.json", trials)
        lock = [{k: v for k, v in row.items() if k != "dev"} for row in rows]
        write_json(out / "locked.json", lock)
        end = monotonic()
        # Controllers have exited. Charge all checkpoint evaluations, even repeated leaders.
        original = SearchAdapter.run
        measured = Counter()

        def counted(self, task, harness, *args, **kwargs):
            measured[task.task_id] += 1
            return original(self, task, harness, *args, **kwargs)

        with patch.object(SearchAdapter, "run", counted):
            for row, h in zip(rows, leaders, strict=True):
                if row["sha"] != h.sha:
                    raise ValueError("checkpoint drift")
                row["fresh"], _ = evaluate(h, test, CATALOG_DIR, feedback=False)
        if measured != {t.id: 120 for t in test} or read_json(out / "locked.json") != lock:
            raise ValueError("incorrect external exposure")
        write_jsonl(out / "checkpoints.jsonl", rows)
        result = summarize(rows, train, test)
        result.update(
            protocol=digest(protocol),
            lock=digest(lock),
            usd=0,
            search_seconds=end - start,
            wall_seconds=monotonic() - start,
            external=sum(measured.values()),
            dev=sum(t["actual"] for t in trials),
        )
        write_json(out / "summary.json", result)
        with (out / "results.csv").open("w") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(
                [
                    "engine",
                    "seed",
                    "generation",
                    "dev_passes",
                    "fresh_passes",
                    "executions",
                    "action",
                ]
            )
            for r in rows:
                writer.writerow(
                    [
                        r["engine"],
                        r["seed"],
                        r["generation"],
                        sum(r["dev"]["scores"].values()),
                        sum(r["fresh"]["scores"].values()),
                        r["executions"],
                        r["action"],
                    ]
                )
        print(result["dev"], result["external"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gear", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--run-sha")
    args = parser.parse_args()
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(1800)
    run(args.gear, args.out, args.run_sha)
