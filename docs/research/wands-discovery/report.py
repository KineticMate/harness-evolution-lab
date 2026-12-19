"""Reconcile both rankings ledgers, produce a per-seed result table and aggregates."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from scripts.wands_audit import ARMS, GENERATIONS, _bootstrap, audit
from scripts.wands_fixture import load_panel

DOC = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_archive(out, archive, controls):
    expected = read(DOC.parent / "product-external/summary.json")["wands"]["rankings_sha256"]
    if sha(archive) != expected:
        raise ValueError("unrecognized historical rankings")
    table = {r["id"]: r["results"] for r in map(json.loads, archive.open())}
    counts = Counter()
    for r in map(json.loads, (out / "rankings.jsonl").open()):
        if r["sha"] not in controls or r["panel"] not in ("all", "original"):
            continue
        key = r["id"] if r["panel"] == "all" else "list" + r["id"][1:]
        previous = table[key][r["sha"]]
        if previous["top"] != r["top"] or previous["pool"] != r["pools"]:
            raise ValueError(f"archive mismatch {key} {r['sha']}")
        counts[r["panel"]] += 1
    if counts != {"all": 960, "original": 120}:
        raise ValueError("missing continuity checks")
    return dict(counts)


def details(out, base):
    lists = {t.id: t for t in load_panel("final") if t.category == "list"}
    rows = {}
    scores = {}
    for r in map(json.loads, (out / "rankings.jsonl").open()):
        if r["panel"] != "final" or r["id"] not in lists:
            continue
        task = lists[r["id"]]
        pool = set().union(*r["pools"])
        top = set(r["top"])
        coverage = [not top.isdisjoint(group) for group in task.relevant_groups]
        in_pool = sum(not pool.isdisjoint(group) for group in task.relevant_groups)
        scores[r["sha"], r["id"]] = coverage
        group = rows.setdefault(r["sha"], Counter())
        group["missing"] += 3 - in_pool
        group["cut"] += in_pool - sum(coverage)
        group["list_calls"] += len(r["pools"])
        group["multi"] += len(r["pools"]) > 1
    for h, group in rows.items():
        changes = [(scores[base, i], scores[h, i]) for i in lists]
        group["wins"] = sum(all(b) and not all(a) for a, b in changes)
        group["losses"] = sum(all(a) and not all(b) for a, b in changes)
        group["lost_groups"] = sum(
            x and not y for a, b in changes for x, y in zip(a, b, strict=True)
        )

    def by_seed(arm, g):
        return {
            r["seed"]: {t.family_id: int(all(scores[r["sha"], t.id])) for t in lists.values()}
            for r in read(out / "locked.json")
            if r["arm"] == arm and r["g"] == g
        }

    return rows, {
        "hybrid_g5_vs_g1": _bootstrap(by_seed("current", 1), by_seed("current", 5)),
        "hybrid_g5_vs_gear_g5": _bootstrap(by_seed("gear", 5), by_seed("current", 5)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--previous", type=Path, required=True)
    args = parser.parse_args()
    out = args.out
    lock = read(out / "lock.json")
    for file, value in lock.items():
        if sha(out / file) != value:
            raise ValueError(f"changed after lock: {file}")
    counts = read(out / "run.json")
    scored = audit(out)
    if scored["rankings_sha256"] != counts["rankings_sha256"]:
        raise ValueError("ranking ledger changed")
    raw = read(out / "locked.json")
    base = raw[0]["sha"]
    controls = {r["sha"] for r in raw if r["arm"] == "fixed" and r["g"] in (0, 5)}
    prior = check_archive(out, args.previous, controls)
    stats, post_hoc = details(out, base)
    rows = []
    for r, c in zip(raw, scored["checkpoints"], strict=True):
        a, b = c["panels"], c["approved_panels"]
        m = a["final"]
        extra = stats[r["sha"]]
        if extra["missing"] + extra["cut"] + m["list_lines"] != 180:
            raise ValueError("grade disagreement")
        row = {
            **r,
            **extra,
            "original": a["original"]["list_complete"],
            "singles480": a["all"]["singles_at5"],
            "approved_complete": b["final"]["list_complete"],
            "approved_singles": b["final"]["singles_at5"],
            "approved_480": b["all"]["singles_at5"],
            **{
                k: m[k]
                for k in ("lists_0", "lists_1", "lists_2", "lists_3", "list_lines", "singles_at5")
            },
            **{k: v["complete"] for k, v in m["style_breakdown"].items()},
        }
        rows.append(row)
    with (DOC / "results.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    curves = {}
    receipts = read(out / "receipts.json")
    budgets = {}
    for arm in ARMS:
        curves[arm] = []
        for g in GENERATIONS:
            panel = [r for r in rows if r["arm"] == arm and r["g"] == g]
            curves[arm].append(
                {
                    k: mean(r[k] for r in panel)
                    for k, v in panel[0].items()
                    if isinstance(v, int) and k != "seed"
                }
                | {"actions": dict(Counter(r["step"] for r in panel))}
            )
        budgets[arm] = {
            k: mean(r[k] for r in receipts if r["arm"] == arm)
            for k in ("controller", "controller_calls", "probe_requests", "probe_calls")
        }
    gate = read(out / "gate.json")
    probe = read(out / "probes.json")[base]
    summary = dict(
        run=counts,
        post_hoc=post_hoc,
        lock=lock,
        verified_archive_rows=prior,
        checkpoints=len(raw),
        policies=scored["unique_hashes"],
        reviewed=len(gate),
        accepted=sum(r["review"]["accepted"] for r in gate),
        reasons=dict(Counter(k for r in gate for k in r["review"]["reasons"])),
        budgets=budgets,
        intervals={k: v for k, v in scored.items() if k.startswith("paired_")},
        curves=curves,
    )
    with (DOC / "probes.csv").open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["action", *next(iter(probe["probes"].values()))], lineterminator="\n"
        )
        writer.writeheader()
        for name, value in probe["probes"].items():
            writer.writerow({"action": name, **value})
    summary["diagnosis"] = probe["diagnosis"]
    summary["actions_at_g0"] = len(probe["probes"])
    (DOC / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    for k, v in curves.items():
        print(k, [r["lists_3"] for r in v], v[-1])


if __name__ == "__main__":
    main()
