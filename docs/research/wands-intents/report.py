"""Reconcile the policy lock, independent grades and per-seed cost accounting."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import mean

import yaml

from hel.adapters.search.policies import RETRIEVAL
from hel.core.util import read_json, sha256_file, write_json
from scripts.intents_audit import ARMS, GENERATIONS, SEEDS, audit
from scripts.intents_fixture import load_panel

DOC = Path(__file__).resolve().parent


def paired_results(tasks, hits, raw, refs):
    """Export seed counts in the same family order used for paired resampling."""
    groups = {arm: [r["sha"] for r in raw if r["arm"] == arm and r["g"] == 5] for arm in ARMS}
    groups["prior"] = refs["prior"]
    groups["current_g1"] = [r["sha"] for r in raw if r["arm"] == "current" and r["g"] == 1]
    with (DOC / "paired.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["family", *groups])
        ordered = sorted(tasks.values(), key=lambda t: t.family_id)
        for i, task in enumerate(ordered, start=1):
            counts = [sum(all(hits[h, task.id]) for h in group) for group in groups.values()]
            writer.writerow([i, *counts])


def report(out):
    run = read_json(out / "run.json")
    lock = read_json(out / "lock.json")
    for path, sha in lock.items():
        if sha256_file(out / path) != sha:
            raise ValueError(f"{path} changed after lock")
    grades = audit(out)
    if run["rankings_sha256"] != grades["rankings_sha256"]:
        raise ValueError("ranking ledger changed")
    raw = read_json(out / "locked.json")
    refs = read_json(out / "references.json")
    policies = read_json(out / "policies.json")
    tasks = {t.id: t for t in load_panel("fresh")}
    hits = {}
    for r in map(json.loads, (out / "rankings.jsonl").open()):
        if r["panel"] != "fresh":
            continue
        hits[r["sha"], r["id"]] = [
            not set(g).isdisjoint(r["top"]) for g in tasks[r["id"]].relevant_groups
        ]
    metrics = {}
    for h, blocks in grades["by_sha"].items():
        fresh = blocks["fresh"]
        changes = [(hits[raw[0]["sha"], i], hits[h, i]) for i in tasks]
        count = Counter(sum(b) for _, b in changes)
        if (
            count[3] != fresh["list_complete"]
            or sum(sum(b) for _, b in changes) != fresh["list_lines"]
        ):
            raise ValueError("inconsistent regrade")
        metrics[h] = {k: v for k, v in fresh.items() if k not in ("styles", "singles_at5")}
        metrics[h].update(
            previous=blocks["final"]["list_complete"],
            singles180=blocks["final"]["singles_at5"],
            archived=blocks["original"]["list_complete"],
            singles480=blocks["all"]["singles_at5"],
            gained=sum(not all(a) and all(b) for a, b in changes),
            broken=sum(all(a) and not all(b) for a, b in changes),
            lost_groups=sum(x and not y for a, b in changes for x, y in zip(a, b, strict=True)),
            **{f"covered_{i}": count[i] for i in range(3)},
            **{
                f"{label}_{k}": v
                for label, values in fresh["styles"].items()
                for k, v in values.items()
            },
        )
    results = []
    for r in raw:
        h = r["sha"]
        plan = yaml.safe_load(policies[h][RETRIEVAL]).get("execution", {})
        results.append(
            {
                **r,
                "split": plan.get("split", "none"),
                "merge": plan.get("merge", "none"),
                "approved_complete": metrics[r["approved"]]["list_complete"],
                **metrics[h],
            }
        )
    with (DOC / "results.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=results[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    costs = {}
    curves = {}
    receipts = read_json(out / "receipts.json")
    for arm in ARMS:
        sub = [r for r in receipts if r["arm"] == arm]
        if {r["seed"] for r in sub} != set(SEEDS):
            raise ValueError("seed mismatch")
        if any(
            sum(r["charges"]) != r["controller"]
            or r["controller"] > 960
            or r["probe_requests"] > r["full_menu_requests"]
            for r in sub
        ):
            raise ValueError("invalid budgets")
        costs[arm] = {
            k: mean(r[k] for r in sub)
            for k in (
                "controller",
                "probe_requests",
                "full_menu_requests",
                "probe_calls",
                "controller_calls",
            )
        }
        curves[arm] = []
        for g in GENERATIONS:
            panel = [r for r in results if r["arm"] == arm and r["g"] == g]
            values = {
                k: mean(r[k] for r in panel)
                for k, v in panel[0].items()
                if isinstance(v, int) and k != "seed"
            }
            values.update(
                {k: dict(Counter(r[k] for r in panel)) for k in ("step", "split", "merge")}
            )
            curves[arm].append(values)
    references = {
        k: {m: mean(metrics[h][m] for h in hs) for m in metrics[hs[0]]} for k, hs in refs.items()
    }
    gate = read_json(out / "gate.json")
    with (DOC / "reviews.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(
            ["arm", "seed", "g", "sha", "net_validation", "requests_losing_group", "reasons"]
        )
        for r in gate:
            review = r["review"]
            writer.writerow(
                [
                    r["arm"],
                    r["seed"],
                    r["g"],
                    r["sha"],
                    sum(review["family_net"].values()),
                    len(review["violations"].get("lost_group", [])),
                    " ".join(review["reasons"]),
                ]
            )
    checks = {
        a: dict(
            reviewed=sum(r["arm"] == a for r in gate),
            accepted=sum(r["review"]["accepted"] for r in gate if r["arm"] == a),
            reasons=dict(
                Counter(reason for r in gate if r["arm"] == a for reason in r["review"]["reasons"])
            ),
        )
        for a in ARMS
    }
    summary = dict(
        lock=lock,
        run=run,
        curves=curves,
        budgets=costs,
        references=references,
        reviews=checks,
        intervals=grades["intervals"],
        unique_policies=len(policies),
        checkpoints=len(raw),
    )
    write_json(DOC / "summary.json", summary)
    paired_results(tasks, hits, raw, refs)
    for k, v in curves.items():
        print(k, [r["list_complete"] for r in v], v[-1]["split"], checks[k])
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    report(cli.parse_args().out)
