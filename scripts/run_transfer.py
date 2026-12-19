"""Pin, run and audit protected Product Search with independent retrieval controls."""

import argparse
import csv
import tempfile
from dataclasses import replace
from pathlib import Path

import yaml

from hel.adapters.search.policies import CONSTRAINTS, REWRITE
from hel.core.harness import compute_sha, load_harness
from hel.core.util import read_json, read_jsonl, sha256_file, write_json
from hel.evolution.capability_gap import _observed_pool
from scripts.audit_p14b import require
from scripts.p14b_lab import REPO, SEEDS
from scripts.product_lab import ARMS, stage_product, train_trial
from scripts.run_p14b import digest
from scripts.run_product_search import audit_training, challenge, freeze, score, validate_lock
from scripts.transfer_discover import DISCOVERY_CAP, PAST, transfer_dev
from scripts.transfer_lab import TransferLab
from scripts.transfer_metrics import group_profile, safe, summarize

STUDY = REPO / "docs/research/product-retrieval"
CHECKS = {
    "filter-check": ("base", "guarded"),
    "alone-check": ("base", "retrieval"),
    "both-check": ("guarded", "joint"),
}
PROOF = (
    "filter.yaml",
    "rewrite.yaml",
    "stock.yaml",
    "diagnosis.json",
    "discovery.json",
    "filters.json",
    "retrieval.json",
    *(f"{name}/receipt.json" for name in CHECKS),
)


def controls(folder, dev):
    base = load_harness(REPO / "harnesses/search-agent")

    def policy(edits):
        files = {**base.files, **edits}
        return replace(base, files=files, sha=compute_sha(files))

    old = (PAST / "proof/accepted.yaml").read_text()
    guarded = (folder / "filter.yaml").read_text()
    learned = (folder / "rewrite.yaml").read_text()
    single = yaml.safe_load(old)
    single["span_rule"]["protect_intent"] = yaml.safe_load(guarded)["span_rule"]["protect_intent"]
    variants = dict(
        base=base,
        previous=policy({CONSTRAINTS: old}),
        guard_only=policy(
            {
                CONSTRAINTS: yaml.safe_dump(
                    single, sort_keys=False, default_flow_style=None, width=100
                )
            }
        ),
        guarded=policy({CONSTRAINTS: guarded}),
        retrieval=policy({REWRITE: learned}),
        joint=policy({CONSTRAINTS: guarded, REWRITE: learned}),
        stock=policy({CONSTRAINTS: guarded, REWRITE: (folder / "stock.yaml").read_text()}),
    )
    require(
        variants["previous"].sha
        == read_json(PAST / "proof/verification/receipt.json")["candidate_sha"],
        "previous filter drift",
    )
    discovery = read_json(folder / "discovery.json")
    n = len(dev.tasks)
    retrieval = read_json(folder / "retrieval.json")
    expected = dict(
        stock=n,
        diagnose=n * (1 + len(read_json(folder / "diagnosis.json")["alternatives"])),
        filter=n * len(read_json(folder / "filters.json")["trials"]),
        retrieval=2 * n * len(retrieval["trials"]),
        verify_filter=n * 3,
        verify_alone=n * 3,
        verify_both=n * 3,
    )
    require(
        discovery["dev"] == dev.checksum
        and discovery["parent"] == base.sha
        and discovery["calls"] == expected
        and sum(expected.values()) <= DISCOVERY_CAP
        and discovery["status"] == "ACCEPT_FOR_OFFLINE_COMPARISON",
        "invalid DEV discovery",
    )
    winner = next(t for t in retrieval["trials"] if t["sha"] == variants["joint"].sha)
    require(
        winner["paired"]["target_families"] >= 2
        and winner["pool"]["gained"]
        and not winner["pool"]["lost"],
        "retrieval evidence failure",
    )
    for foldername, (src, dst) in CHECKS.items():
        rec = read_json(folder / foldername / "receipt.json")
        paired = rec["paired"]
        require(
            rec["accepted"]
            and not rec["reasons"]
            and rec["calls"] == 3 * n
            and rec["task_count"] == n
            and rec["rollback"]["outputs_match"]
            and rec["rollback"]["files_match"]
            and rec["parent_sha"] == rec["rollback"]["restored_sha"] == variants[src].sha
            and rec["candidate_sha"] == variants[dst].sha
            and paired["candidate_successes"] > paired["parent_successes"]
            and not any(
                paired[k]
                for k in (
                    "regressed_task_ids",
                    "new_forbidden_task_ids",
                    "new_empty_task_ids",
                    "lost_group_task_ids",
                    "tool_overuse_task_ids",
                )
            ),
            "invalid verification or rollback",
        )
    return variants


def protocol(folder):
    dev = transfer_dev()
    variants = controls(folder, dev)
    _, pins = freeze()
    sources = [
        *sorted((REPO / "scripts").glob("*transfer*.py")),
        *sorted((REPO / "scripts").glob("*repair*.py")),
        REPO / "scripts/audit_search_coverage.py",
        STUDY / "method.md",
    ]
    pins["sources"].update({str(p.relative_to(REPO)): sha256_file(p) for p in sources})
    pins.update(
        training=dev.checksum,
        cap=TransferLab.cap,
        challenge=sha256_file(STUDY / "queries.json"),
        names=list(variants),
        direct=[h.sha for h in variants.values()],
        proof={f: sha256_file(folder / f) for f in PROOF},
        discovery=read_json(folder / "discovery.json")["calls"],
    )
    return dev, variants, pins


def study_checks(out, trials, dev, variants, lock):
    validate_lock(lock, trials, n=len(dev.tasks), cap=TransferLab.cap)
    checks = []
    for trial in trials:
        arm, seed = trial["arm"], trial["seed"]
        folder = out / arm / str(seed)
        attempts = read_json(folder / "attempts.json")
        train = read_json(folder / "training.json")
        leaders = read_json(folder / "champions.json")
        if arm != "fixed":
            first = {a["action"]: a["sha"] for a in attempts if a["generation"] == 1}
            second = {a["action"]: a["sha"] for a in attempts if a["generation"] == 2}
            require(
                first.get("induced-span") == variants["guarded"].sha
                and "constraint-filter" in first,
                "unequal access to protection",
            )
            require("learned-retrieval" in second, "missing retrieval slot")
            if second["learned-retrieval"] == variants["joint"].sha:
                require(
                    second.get("mined-expansions") == variants["stock"].sha, "stock rewrite drift"
                )
        for g in range(1, len(leaders)):
            profile = group_profile(dev.tasks, train[leaders[g - 1]], train[leaders[g]])
            checks.append(dict(arm=arm, seed=seed, g=g, safe=safe(profile), **profile))
    return checks


def audit(folder, out):
    dev, variants, pins = protocol(folder)
    require(read_json(out / "protocol.json") == pins, "protocol drift")
    lock, trials = read_json(out / "locked.json"), read_json(out / "trials.json")
    require(
        study_checks(out, trials, dev, variants, lock) == read_json(out / "transitions.json"),
        "DEV gate drift",
    )
    tasks, products = challenge(dev, pins, queries=STUDY / "queries.json")
    audit_training(out, dev, trials, lock, products)
    blocks = read_jsonl(out / "grades.jsonl")
    summary = summarize(
        out,
        pins,
        lock,
        trials,
        blocks[: len(lock)],
        blocks[len(lock) :],
        tasks,
        products,
        read_json(out / "pools.json"),
    )
    require(summary == read_json(out / "summary.json"), "summary mismatch")
    print("Verified call ledgers, locked leaders, access to both edits and paired results.")


def run(gear, folder, out, pin):
    dev, variants, pins = protocol(folder)
    require(pin == digest(pins), "incorrect protocol digest")
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "protocol.json", pins)
    lock, leaders, trials = [], [], []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        code = stage_product(gear, Path(tmp).resolve(), cap=TransferLab.cap)
        for i, seed in enumerate(SEEDS):
            i %= len(ARMS)
            for arm in ARMS[i:] + ARMS[:i]:
                rows, configs, receipt = train_trial(
                    out,
                    code,
                    arm,
                    seed,
                    dev,
                    lab_class=TransferLab,
                    repair=variants["guarded"].read(CONSTRAINTS),
                    rewrite=variants["joint"].read(REWRITE),
                )
                lock.extend(rows)
                leaders.extend(configs)
                trials.append(receipt)
                write_json(out / "trials.json", trials)
                print(arm, seed, receipt["actual"], receipt["stop"], flush=True)
    write_json(out / "transitions.json", study_checks(out, trials, dev, variants, lock))
    write_json(out / "locked.json", lock)
    print("LOCK", digest(lock), flush=True)
    require(protocol(folder)[2] == pins, "source drift")
    tasks, products = challenge(dev, pins, queries=STUDY / "queries.json")
    require(len(tasks) == 60, "invalid challenge")
    pools = {k: {} for k in variants}

    def observe(i, task_id, spans):
        if i >= len(lock):
            pools[pins["names"][i - len(lock)]][task_id] = sorted(_observed_pool(spans))

    results = score(
        out,
        lock + [{"sha": h.sha} for h in variants.values()],
        leaders + list(variants.values()),
        tasks,
        products,
        observe=observe,
    )
    require(read_json(out / "locked.json") == lock and protocol(folder)[2] == pins, "input drift")
    write_json(out / "pools.json", pools)
    blocks = results[: len(lock)]
    summary = summarize(
        out, pins, lock, trials, blocks, results[len(lock) :], tasks, products, pools
    )
    write_json(out / "summary.json", summary)
    with (out / "results.csv").open("w") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[*lock[0], "test_passes", "test_size", "forbidden_hits"],
            lineterminator="\n",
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
    print(summary["direct_passes"], summary["total_calls"], "USD 0", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--proof", type=Path, required=True)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--gear", type=Path)
    cli.add_argument("--audit", type=Path)
    cli.add_argument("--pin")
    args = cli.parse_args()
    if args.audit:
        audit(args.proof, args.audit)
    elif not args.pin:
        print(digest(protocol(args.proof)[2]))
    elif args.gear and args.out:
        run(args.gear, args.proof, args.out.resolve(), args.pin)
    else:
        cli.error("--pin requires --gear and a new --out")
