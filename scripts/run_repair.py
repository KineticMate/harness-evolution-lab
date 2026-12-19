"""Freeze, run and audit P5 on new Product Search families after a verified DEV edit."""

import argparse
import csv
import tempfile
from dataclasses import replace
from pathlib import Path

from hel.adapters.search.policies import CONSTRAINTS
from hel.core.harness import compute_sha, load_harness
from hel.core.util import read_json, read_jsonl, sha256_file, write_json
from scripts.audit_p14b import require, verify_result
from scripts.p14_runtime import REPO
from scripts.p14b_lab import SEEDS
from scripts.product_lab import ARMS, stage_product, train_trial
from scripts.product_summary import _family_ci
from scripts.repair_discover import DISCOVERY_LIMIT, training
from scripts.repair_lab import RepairLab
from scripts.run_p14b import digest
from scripts.run_product_search import (
    audit_training,
    challenge,
    freeze,
    report,
    score,
    validate_lock,
)

STUDY = REPO / "docs/research/product-repair"
PROOF = (
    "diagnosis.json",
    "legacy.json",
    "synthesis.json",
    "discovery.json",
    "proposal.json",
    "verification/receipt.json",
    "accepted.yaml",
)


def admission(folder, dev):
    parent = load_harness(REPO / "harnesses/search-agent")
    edit = (folder / "accepted.yaml").read_text()
    files = {**parent.files, CONSTRAINTS: edit}
    candidate = replace(parent, files=files, sha=compute_sha(files))
    discovery = read_json(folder / "discovery.json")
    receipt = read_json(folder / "verification/receipt.json")
    diagnosis = read_json(folder / "diagnosis.json")
    proposal = read_json(folder / "proposal.json")
    paired = receipt["paired"]
    rollback = receipt["rollback"]
    n = len(dev.tasks)
    expected = dict(
        p2=n * (1 + len(diagnosis["alternatives"])),
        p3=n * len(read_json(folder / "synthesis.json")["trials"]),
        p4=n * 3,
    )
    require(
        discovery["dev"] == dev.checksum
        and discovery["parent"] == parent.sha
        and discovery["tasks"] == n == receipt["task_count"]
        and discovery["result"] == "ACCEPT_FOR_OFFLINE_COMPARISON"
        and discovery["calls"] == expected
        and sum(expected.values()) <= DISCOVERY_LIMIT
        and receipt["calls"] == expected["p4"],
        "invalid discovery",
    )
    require(
        receipt["accepted"]
        and not receipt["reasons"]
        and receipt["candidate_sha"] == candidate.sha
        and proposal["edits"] == {CONSTRAINTS: edit}
        and paired["candidate_successes"] > paired["parent_successes"]
        and not any(
            paired[k]
            for k in ("regressed_task_ids", "new_forbidden_task_ids", "tool_overuse_task_ids")
        )
        and parent.sha
        == proposal["base_harness_sha"]
        == receipt["parent_sha"]
        == rollback["restored_sha"]
        and rollback["files_match"]
        and rollback["outputs_match"],
        "invalid admission",
    )
    repaired = set(diagnosis["repair_ids"]) & set(paired["repaired_task_ids"])
    require(len({t.family_id for t in dev.tasks if t.id in repaired}) >= 2, "insufficient repairs")
    return [parent, candidate]


def protocol(folder):
    dev = training()
    controls = admission(folder, dev)
    _, pins = freeze()
    sources = [*sorted((REPO / "scripts").glob("*repair*.py")), STUDY / "method.md"]
    pins["sources"].update({str(f.relative_to(REPO)): sha256_file(f) for f in sources})
    pins.update(
        training=dev.checksum,
        former_challenge=pins["challenge"],
        cap=RepairLab.cap,
        challenge=sha256_file(STUDY / "queries.json"),
        direct=[h.sha for h in controls],
        proof={rel: sha256_file(folder / rel) for rel in PROOF},
        discovery=read_json(folder / "discovery.json")["calls"],
    )
    return dev, controls, pins


def direct_effect(before, after, tasks):
    deltas = []
    new_ids = losses = wins = 0
    for t in tasks:
        change = after["scores"][t.id] - before["scores"][t.id]
        deltas.append((t.family_id, change))
        wins += change == 1
        losses += change == -1
        new_ids += len(
            (set(after["rankings"][t.id]) - set(before["rankings"][t.id])) & set(t.forbidden)
        )
    ci = [round(x * 100, 4) for x in _family_ci(deltas)]
    return dict(
        passes=[sum(b["scores"].values()) for b in (before, after)],
        products_returned=[sum(map(len, b["rankings"].values())) for b in (before, after)],
        forbidden_ids=[b["forbidden_hits"] for b in (before, after)],
        wins=wins,
        losses=losses,
        new_forbidden_ids=new_ids,
        delta_pp=round(100 * (wins - losses) / len(tasks), 4),
        ci95_pp=ci,
        transfer=ci[0] > 0 and not losses and not new_ids,
    )


def summarize(out, pins, lock, trials, blocks, direct, tasks, products):
    require(len(tasks) == 60, "wrong validation size")
    require([b["sha"] for b in direct] == pins["direct"], "direct configuration drift")
    for block in direct:
        verify_result(block, tasks, products)
    summary = report(out, lock, trials, blocks, tasks, products, pins, n=177, cap=RepairLab.cap)
    summary["direct"] = direct_effect(*direct, tasks)
    summary["direct_calls"] = len(tasks) * 2
    summary["discovery_calls"] = sum(pins["discovery"].values())
    summary["total_calls"] = sum(
        summary[k] for k in ("discovery_calls", "training_calls", "test_calls", "direct_calls")
    )
    by_sha = {}
    for block in [*direct, *blocks]:
        require(by_sha.setdefault(block["sha"], block) == block, "non-deterministic grades")
    final = {
        (r["arm"], r["seed"]): block for r, block in zip(lock, blocks, strict=True) if r["g"] == 5
    }
    summary["g5_new_forbidden_ids_vs_fixed"] = {
        arm: sum(
            len(
                (
                    set(final[arm, seed]["rankings"][t.id])
                    - set(final["fixed", seed]["rankings"][t.id])
                )
                & set(t.forbidden)
            )
            for seed in SEEDS
            for t in tasks
        )
        for arm in ARMS[1:]
    }
    return summary


def check_slates(out, trials, pins):
    for trial in trials:
        path = out / trial["arm"] / str(trial["seed"])
        first = [a for a in read_json(path / "attempts.json") if a["generation"] == 1]
        if trial["arm"] != "fixed":
            require(
                len(first) == 3
                and {a["action"] for a in first} >= {"induced-span", "constraint-filter"}
                and next(a["sha"] for a in first if a["action"] == "induced-span")
                == pins["direct"][1],
                "unequal access to the verified filter",
            )


def audit(folder, out):
    dev, _, pins = protocol(folder)
    require(read_json(out / "protocol.json") == pins, "protocol drift")
    lock, trials = read_json(out / "locked.json"), read_json(out / "trials.json")
    check_slates(out, trials, pins)
    tasks, products = challenge(dev, pins, queries=STUDY / "queries.json")
    audit_training(out, dev, trials, lock, products)
    blocks = read_jsonl(out / "grades.jsonl")
    summary = summarize(out, pins, lock, trials, blocks[:-2], blocks[-2:], tasks, products)
    require(summary == read_json(out / "summary.json"), "summary drift")
    print("Verified DEV counters, equal access, locked leaders and transfer scores.")


def run(gear, folder, out, pin):
    dev, controls, pins = protocol(folder)
    require(pin == digest(pins), "protocol pin mismatch")
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "protocol.json", pins)
    lock, leaders, trials = [], [], []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        code = stage_product(gear, Path(tmp).resolve(), cap=RepairLab.cap)
        for i, seed in enumerate(SEEDS):
            i %= len(ARMS)
            for arm in ARMS[i:] + ARMS[:i]:
                rows, configs, receipt = train_trial(
                    out,
                    code,
                    arm,
                    seed,
                    dev,
                    lab_class=RepairLab,
                    repair=controls[1].read(CONSTRAINTS),
                )
                lock.extend(rows)
                leaders.extend(configs)
                trials.append(receipt)
                write_json(out / "trials.json", trials)
                print(arm, seed, receipt["actual"], receipt["stop"], flush=True)
    validate_lock(lock, trials, n=len(dev.tasks), cap=RepairLab.cap)
    check_slates(out, trials, pins)
    write_json(out / "locked.json", lock)
    print("LOCK", digest(lock), flush=True)
    require(protocol(folder)[2] == pins, "protocol drift before validation")
    tasks, products = challenge(dev, pins, queries=STUDY / "queries.json")
    require(len(tasks) == 60, "wrong challenge size")
    results = score(
        out, lock + [{"sha": h.sha} for h in controls], leaders + controls, tasks, products
    )
    require(lock == read_json(out / "locked.json") and protocol(folder)[2] == pins, "source drift")
    blocks = results[:-2]
    summary = summarize(out, pins, lock, trials, blocks, results[-2:], tasks, products)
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
    print("Direct effect", summary["direct"], "total", summary["total_calls"], "USD 0")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repair", type=Path, required=True)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--gear", type=Path)
    cli.add_argument("--audit", type=Path)
    cli.add_argument("--pin")
    args = cli.parse_args()
    if args.audit:
        audit(args.repair, args.audit)
    elif not args.pin:
        print(digest(protocol(args.repair)[2]))
    elif args.gear and args.out:
        run(args.gear, args.repair, args.out.resolve(), args.pin)
    else:
        cli.error("--pin requires --gear and a new --out")
