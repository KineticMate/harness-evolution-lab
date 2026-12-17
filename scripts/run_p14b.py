"""One offline P14.2b three-way search study, followed by blinded checkpoint scoring."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import tempfile
from pathlib import Path
from time import monotonic

from hel.core.util import (
    canonical_json,
    read_json,
    sha256_file,
    sha256_text,
    write_json,
    write_jsonl,
)
from hel.evaluation.datasets import load_dataset
from hel.studies.gear_comparison import tree_sha256
from hel.studies.gear_evaluator import CATALOG, DEV
from hel.studies.gear_offline import HARNESS, HARNESS_SHA
from scripts.p14_runtime import REPO
from scripts.p14b_eval import evaluate
from scripts.p14b_fresh import build
from scripts.p14b_lab import ARMS, CATALOG_DIR, GEAR, GENERATIONS, SEEDS, WIDTH, Lab, stage


def digest(obj):
    return sha256_text(canonical_json(obj))


def label_signature(task):
    return (
        tuple(sorted(tuple(sorted(g)) for g in task.relevant_groups)),
        tuple(sorted(task.forbidden)),
    )


def validate_sets(train, fresh):
    if (
        len(train) != 117
        or len(fresh) != 50
        or any(t.split != "dev" for t in train + fresh)
        or set(map(label_signature, train)) & set(map(label_signature, fresh))
        or len({t.id for t in train + fresh}) != len(train + fresh)
        or len({t.family_id for t in train}) != 39
        or len({t.family_id for t in fresh}) != 25
        or {t.family_id for t in train} & {t.family_id for t in fresh}
        or {t.query.lower().strip() for t in train} & {t.query.lower().strip() for t in fresh}
    ):
        raise ValueError("unapproved fixture shape or query overlap")


def prepare(gear, temp):
    if (
        tree_sha256(REPO / HARNESS) != HARNESS_SHA
        or sha256_file(CATALOG_DIR / "catalog.json") != CATALOG
    ):
        raise ValueError("initial fixture drift")
    dataset = load_dataset("search-v1", "dev")
    if dataset.checksum != DEV:
        raise ValueError("unexpected training data")
    fresh = build(read_json(CATALOG_DIR / "catalog.json"))
    validate_sets(dataset.tasks, fresh)
    code = stage(gear, temp)
    host = [
        *sorted((REPO / "scripts").glob("p14b_*.py")),
        Path(__file__).resolve(),
        REPO / "scripts/p14_runtime.py",
        REPO / "scripts/p14_worker.py",
        *[
            REPO / f"hel/{s}.py"
            for s in (
                "evaluation/scorers",
                "evaluation/runner",
                "evaluation/datasets",
                "evolution/patcher",
                "adapters/search/agent",
                "adapters/search/index",
                "adapters/search/diagnostics",
            )
        ],
    ]
    manifest = {
        "name": "P14.2b",
        "engines": list(ARMS),
        "seeds": list(SEEDS),
        "generations": GENERATIONS,
        "new_per_generation": WIDTH,
        "usd": 0,
        "max_wall_seconds": 1800,
        "training_tasks": 117,
        "fresh_tasks": 50,
        "protocol": "Freeze all DEV decisions before scoring G0-G5 on new public tasks.",
        "primary": "G5 fresh family success averaged over five seeds",
        "secondary": "DEV and fresh G0-G5 trajectories, costs, regressions, feedback counts",
        "bootstrap": "paired families after seed averaging, 10000 samples, seed 1729",
        "training_sha256": DEV,
        "fresh_sha256": digest([t.model_dump() for t in fresh]),
        "catalog_sha256": CATALOG,
        "base_tree_sha256": HARNESS_SHA,
        "gear_revision": GEAR,
        "python": sys.version,
        "host": {str(p.relative_to(REPO)): sha256_file(p) for p in host},
        "controller_tree_sha256": digest(
            {
                str(p.relative_to(code)): sha256_file(p)
                for p in sorted(code.rglob("*"))
                if p.is_file()
            }
        ),
    }
    return dataset.tasks, fresh, code, manifest


def run_train(out, train, code):
    selected = []
    trials = []
    for i, seed in enumerate(SEEDS):
        offset = i % len(ARMS)
        for arm in ARMS[offset:] + ARMS[:offset]:
            start = monotonic()
            folder = out / arm / str(seed)
            folder.mkdir(parents=True)
            os.environ["HEL_ARTIFACTS"] = str(folder / "store")
            lab = Lab(arm, seed, train, folder)
            snapshots = lab.search(code, code.parent / f"{arm}-{seed}")
            for g, (candidate, h) in enumerate(zip(lab.champions, snapshots, strict=True)):
                selected.append((arm, seed, g, candidate, h, lab.blocks[candidate]))
            trial = {
                "engine": arm,
                "seed": seed,
                "attempts": lab.history,
                "champions": lab.champions,
                "elapsed": monotonic() - start,
                "scoring_seconds": lab.scoring_seconds,
            }
            trials.append(trial)
            write_json(out / "trials.json", trials)
            print(arm, seed, "completed", len(lab.blocks), "configurations", flush=True)
    return selected, trials


def metric_rows(rows):
    return [{k: row[k] for k in ("engine", "seed", "generation", "dev", "fresh")} for row in rows]


def run_study(gear, out, pin):
    from scripts.p14b_metrics import summarize

    start = monotonic()
    with tempfile.TemporaryDirectory() as d:
        train, fresh, code, manifest = prepare(gear, Path(d).resolve())
        actual = digest(manifest)
        if pin is None:
            print("Offline protocol SHA-256", actual)
            return
        if actual != pin or not out:
            raise ValueError("reviewed manifest and fresh output directory required")
        out = out.resolve()
        out.mkdir(parents=True, exist_ok=False)
        write_json(out / "protocol.json", manifest)
        journal = {"protocol_sha256": actual, "status": "training", "usd": 0}
        write_json(out / "journal.json", journal)
        try:
            selected, trials = run_train(out, train, code)
            if len(selected) != len(ARMS) * len(SEEDS) * (GENERATIONS + 1):
                raise ValueError("incomplete search")
            # No search controllers remain alive beyond this boundary.
            lock = [
                {"engine": e, "seed": s, "generation": g, "id": key, "sha": h.sha}
                for e, s, g, key, h, _ in selected
            ]
            write_json(out / "locked.json", lock)
            journal.update(
                status="evaluating", locked_sha256=digest(lock), search_seconds=monotonic() - start
            )
            write_json(out / "journal.json", journal)
            write_jsonl(out / "fresh.jsonl", [t.model_dump() for t in fresh])
            rows = []
            for (e, s, g, _, h, dev), record in zip(selected, lock, strict=True):
                test, _ = evaluate(h, fresh, CATALOG_DIR, feedback=False)
                rows.append({**record, "dev": dev, "fresh": test})
                write_json(out / e / str(s) / f"fresh-{g}.json", test)
            if (
                read_json(out / "locked.json") != lock
                or digest([t.model_dump() for t in fresh]) != manifest["fresh_sha256"]
            ):
                raise ValueError("post-freeze drift")
            write_jsonl(out / "checkpoints.jsonl", rows)
            journal["evaluation_end_seconds"] = monotonic() - start
            result = summarize(metric_rows(rows), train, fresh)
            write_json(out / "summary.json", result)
            journal.update(
                status="complete",
                attempts=len(trials),
                retries=0,
                dev_executions=len(train) * sum(len(t["attempts"]) for t in trials),
                fresh_executions=len(fresh) * len(rows),
            )
        except BaseException as exc:
            journal.update(status="stopped", reason=str(exc))
            raise
        finally:
            journal["wall_seconds"] = monotonic() - start
            write_json(out / "journal.json", journal)
        print(canonical_json(journal))


def timeout(*_args):
    raise TimeoutError("P14.2b combined wall limit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gear", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--run-sha")
    args = parser.parse_args()
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(1800)
    run_study(args.gear, args.out, args.run_sha)
