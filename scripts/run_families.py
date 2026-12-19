"""Blind Product Search replay with a separate, family-aware acceptance decision."""

import argparse
import csv
import tempfile
from dataclasses import replace
from pathlib import Path

import yaml

from hel.adapters.search.policies import CONSTRAINTS, RETRIEVAL, REWRITE
from hel.core.harness import compute_sha, load_harness
from hel.core.util import read_json, read_jsonl, sha256_file, write_json
from hel.evolution.capability_gap import _observed_pool
from scripts.audit_p14b import require, verify_result
from scripts.family_lab import FamilyLab, with_setting
from scripts.family_selection import gate
from scripts.p14b_lab import REPO, SEEDS
from scripts.product_lab import ARMS, stage_product, train_trial
from scripts.product_summary import _paired_rows
from scripts.run_p14b import HARNESS, digest, label_signature
from scripts.run_product_search import (
    audit_training,
    challenge,
    grade,
    report,
    score,
    validate_lock,
)
from scripts.run_repair import direct_effect
from scripts.run_transfer import STUDY as PREVIOUS
from scripts.run_transfer import protocol as previous_protocol
from scripts.transfer_metrics import group_profile, pool_profile, safe

STUDY = REPO / "docs/research/product-families"
MODE = "coverage"
CONTRASTS = (
    ("base", "combined"),
    ("base", "ties"),
    ("guarded", "ties"),
    ("p6", "combined"),
    ("plain", "context"),
    ("plain", "rank"),
    ("context", "combined"),
    ("rank", "combined"),
    ("ties", "context"),
)


def variants(old):
    def edit(parent, changes):
        files = {**parent.files, **changes}
        return replace(parent, files=files, sha=compute_sha(files))

    rule = old["guarded"].yaml(CONSTRAINTS)
    rule["span_rule"]["protect_intent"] = "ties"
    ties = edit(
        old["guarded"],
        {CONSTRAINTS: yaml.safe_dump(rule, sort_keys=False, default_flow_style=None, width=100)},
    )
    plain = edit(ties, {REWRITE: old["joint"].read(REWRITE)})
    context = edit(plain, {REWRITE: with_setting(plain, REWRITE, "context_mode", "focused")})
    rank = {RETRIEVAL: with_setting(plain, RETRIEVAL, "intent_ranking", MODE)}
    return dict(
        base=old["base"],
        guarded=old["guarded"],
        p6=old["joint"],
        ties=ties,
        plain=plain,
        context=context,
        rank=edit(plain, rank),
        combined=edit(context, rank),
    )


def protocol():
    dev, old, pins = previous_protocol(PREVIOUS / "proof")
    prior = read_json(PREVIOUS / "protocol.json")
    for key in ("training", "challenge", "proof", "direct"):
        require(pins[key] == prior[key], "P6 input drift")
    panel, products = challenge(dev, pins, queries=PREVIOUS / "queries.json")
    validate_families(panel, products)
    policies = variants(old)
    for f in (
        Path(__file__).resolve(),
        REPO / "scripts/family_lab.py",
        REPO / "scripts/family_selection.py",
        STUDY / "method.md",
    ):
        pins["sources"][str(f.relative_to(REPO))] = sha256_file(f)
    pins.update(
        panel=pins["challenge"],
        challenge=sha256_file(STUDY / "queries.json"),
        names=list(policies),
        direct=[h.sha for h in policies.values()],
        ranking=MODE,
        prior_discovery=pins.pop("discovery"),
    )
    return dev, panel, products, policies, pins


def check_training(out, dev, products, trials, lock, controls):
    validate_lock(lock, trials, n=len(dev.tasks), cap=FamilyLab.cap)
    require(lock[0]["sha"] == load_harness(REPO / HARNESS).sha, "G0 drift")
    audit_training(out, dev, trials, lock, products)
    require(
        [(r["arm"], r["seed"], r["g"]) for r in lock]
        == [(t["arm"], t["seed"], g) for t in trials for g in range(6)],
        "invalid checkpoint order",
    )
    for trial in trials:
        if trial["arm"] == "fixed":
            continue
        attempts = read_json(out / trial["arm"] / str(trial["seed"]) / "attempts.json")
        for g, action in enumerate(("induced-span", "learned-retrieval", "intent-ranking"), 1):
            offered = {a["action"]: a["sha"] for a in attempts if a["generation"] == g}
            require(action in offered, "unequal access to " + action)
            if g == 1:
                require(
                    "constraint-filter" in offered and offered[action] == controls["ties"].sha,
                    "filter drift",
                )


def promoted(dev, panel, products, lock, pins, replay):
    expected = list(dict.fromkeys([r["sha"] for r in lock] + pins["direct"]))
    require([b["sha"] for b in replay] == expected, "gate replay scope")
    by_sha = {b["sha"]: b for b in replay}
    for r in lock:
        require(
            sum(by_sha[r["sha"]]["scores"][t.id] for t in dev.tasks) == r["dev"],
            "DEV score changed on replay",
        )
    decision = gate(lock, pins["direct"][0], dev.tasks, panel, replay, products)
    decision["replay_sha256"] = digest(replay)
    decision["raw_sha256"] = digest(lock)
    decision["protocol"] = digest(pins)
    return decision


def validate_families(tasks, products):
    signatures = {}
    for t in tasks:
        sig = label_signature(t)
        require(signatures.setdefault(t.family_id, sig) == sig, "inconsistent family")
        relevant = {i for g in t.relevant_groups for i in g}
        require(
            all(t.relevant_groups)
            and relevant
            and relevant <= products
            and set(t.forbidden) <= products - relevant,
            "invalid gold",
        )
    require(len(signatures) == len(set(signatures.values())) == 30, "ambiguous families")


def fresh(dev, panel, pins):
    tasks, products = challenge(
        replace(dev, tasks=dev.tasks + panel), pins, queries=STUDY / "queries.json"
    )
    require(
        len(tasks) == len({t.query.strip().casefold() for t in tasks}) == 60
        and len({label_signature(t) for t in tasks}) == 30
        and all(t.split == "dev" and not t.world and not t.checks for t in tasks),
        "challenge schema",
    )
    validate_families(tasks, products)
    return tasks, products


def summarize(
    out, dev, panel, products, lock, trials, pins, replay, approval, tasks, blocks, pools
):
    require(
        digest(promoted(dev, panel, products, lock, pins, replay)) == digest(approval),
        "gate decision drift",
    )
    require([b["sha"] for b in blocks] == [r["sha"] for r in lock] + pins["direct"], "score order")
    by_sha = {}
    for b in blocks:
        verify_result(b, tasks, products)
        require(by_sha.setdefault(b["sha"], b) == b, "nondeterministic evaluations")
    require(set(pools) == set(pins["names"]), "missing direct pools")
    controls = dict(zip(pins["names"], blocks[len(lock) :], strict=True))
    for name, b in controls.items():
        require(set(pools[name]) == set(b["rankings"]), "pool scope")
        for i, ids in pools[name].items():
            require(
                set(b["rankings"][i]) <= set(ids) <= products and len(ids) == len(set(ids)) <= 20,
                "invalid pool",
            )
    summary = report(
        out,
        lock,
        trials,
        blocks[: len(lock)],
        tasks,
        products,
        pins,
        n=len(dev.tasks),
        cap=FamilyLab.cap,
    )
    summary["gate_lock"] = digest(approval)
    summary["gate_vs_raw"] = {}
    for arm in ARMS:
        finals = [r for r in approval["decisions"] if r["arm"] == arm and r["g"] == 5]
        pairs = [
            [grade({**r, "calls": 0}, by_sha[r[k]], tasks, products) for r in finals]
            for k in ("raw", "selected")
        ]
        summary["gate_vs_raw"][arm] = _paired_rows(
            *pairs, [t.id for t in tasks], {t.id: t.family_id for t in tasks}
        )
    summary["direct_passes"] = {name: sum(b["scores"].values()) for name, b in controls.items()}
    summary["effects"] = {}
    for src, dst in CONTRASTS:
        left, right = controls[src], controls[dst]
        effect = direct_effect(left, right, tasks)
        profile = group_profile(tasks, left, right)
        pool = pool_profile(tasks, pools[src], pools[dst])
        effect["passes_gate"] = effect.pop("transfer") and safe(profile) and not pool["lost"]
        summary["effects"][dst + "_vs_" + src] = dict(**effect, profile=profile, pool=pool)
    summary["complete_intents"] = {
        name: sum(
            all(set(b["rankings"][t.id]).intersection(g) for g in t.relevant_groups)
            and not set(b["rankings"][t.id]).intersection(t.forbidden)
            for t in tasks
            if len(t.relevant_groups) == 3
        )
        for name, b in controls.items()
    }
    summary["gate_calls"] = len(replay) * (len(dev.tasks) + len(panel))
    summary["direct_calls"] = len(controls) * len(tasks)
    summary["total_calls"] = sum(
        summary[k] for k in ("training_calls", "test_calls", "gate_calls", "direct_calls")
    )
    rows = []
    for row, decision in zip(lock, approval["decisions"], strict=True):
        raw = by_sha[row["sha"]]
        selected = by_sha[decision["selected"]]
        rows.append(
            dict(
                **row,
                raw_passes=sum(raw["scores"].values()),
                gate=decision["action"],
                selected_sha=decision["selected"],
                selected_passes=sum(selected["scores"].values()),
                raw_lost_groups=group_profile(tasks, controls["base"], raw)["lost_groups"],
                selected_lost_groups=group_profile(tasks, controls["base"], selected)[
                    "lost_groups"
                ],
            )
        )
    summary["accepted_curve"] = {
        a: [
            sum(r["selected_passes"] for r in rows if r["arm"] == a and r["g"] == g) / len(SEEDS)
            for g in range(6)
        ]
        for a in ARMS
    }
    return summary, rows


def run(gear, out, pin):
    dev, panel, products, controls, pins = protocol()
    require(pin == digest(pins), "incorrect protocol digest")
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "protocol.json", pins)
    lock, leaders, trials = [], [], []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        code = stage_product(gear, Path(tmp).resolve(), cap=FamilyLab.cap)
        for i, seed in enumerate(SEEDS):
            i %= len(ARMS)
            for arm in ARMS[i:] + ARMS[:i]:
                rows, configs, receipt = train_trial(
                    out,
                    code,
                    arm,
                    seed,
                    dev,
                    lab_class=FamilyLab,
                    repair=controls["ties"].read(CONSTRAINTS),
                    rewrite=controls["context"].read(REWRITE),
                    ranking=MODE,
                )
                lock.extend(rows)
                leaders.extend(configs)
                trials.append(receipt)
                write_json(out / "trials.json", trials)
                print(arm, seed, receipt["actual"], receipt["stop"], flush=True)
    check_training(out, dev, products, trials, lock, controls)
    write_json(out / "locked.json", lock)
    print("RAW LOCK", digest(lock), flush=True)
    configs = leaders + list(controls.values())
    unique = {h.sha: h for h in configs}
    (out / "gate").mkdir()
    replay = score(
        out / "gate",
        [dict(sha=k) for k in unique],
        list(unique.values()),
        dev.tasks + panel,
        products,
    )
    approval = promoted(dev, panel, products, lock, pins, replay)
    write_json(out / "gate.json", approval)
    print("GATE LOCK", digest(approval), flush=True)
    require(protocol()[-1] == pins, "source drift")
    tasks, _ = fresh(dev, panel, pins)
    pools = {k: {} for k in controls}

    def observe(i, task_id, spans):
        if i >= len(lock):
            pools[pins["names"][i - len(lock)]][task_id] = sorted(_observed_pool(spans))

    blocks = score(
        out, [dict(sha=h.sha) for h in configs], configs, tasks, products, observe=observe
    )
    require(
        protocol()[-1] == pins
        and read_json(out / "locked.json") == lock
        and digest(read_json(out / "gate.json")) == digest(approval),
        "input drift",
    )
    write_json(out / "pools.json", pools)
    summary, rows = summarize(
        out, dev, panel, products, lock, trials, pins, replay, approval, tasks, blocks, pools
    )
    write_json(out / "summary.json", summary)
    with (out / "results.csv").open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(summary["direct_passes"], summary["total_calls"], "USD 0", flush=True)


def audit(out):
    dev, panel, products, controls, pins = protocol()
    require(pins == read_json(out / "protocol.json"), "protocol drift")
    lock, trials = read_json(out / "locked.json"), read_json(out / "trials.json")
    check_training(out, dev, products, trials, lock, controls)
    tasks, _ = fresh(dev, panel, pins)
    summary, rows = summarize(
        out,
        dev,
        panel,
        products,
        lock,
        trials,
        pins,
        read_jsonl(out / "gate/grades.jsonl"),
        read_json(out / "gate.json"),
        tasks,
        read_jsonl(out / "grades.jsonl"),
        read_json(out / "pools.json"),
    )
    require(summary == read_json(out / "summary.json"), "summary mismatch")
    with (out / "results.csv").open() as stream:
        require(
            list(csv.DictReader(stream)) == [{k: str(v) for k, v in row.items()} for row in rows],
            "table drift",
        )
    print("Verified training counters, family decisions, rankings and paired results.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--gear", type=Path)
    cli.add_argument("--audit", type=Path)
    cli.add_argument("--pin")
    args = cli.parse_args()
    if args.audit:
        audit(args.audit)
    elif not args.pin:
        print(digest(protocol()[-1]))
    elif args.gear and args.out:
        run(args.gear, args.out.resolve(), args.pin)
    else:
        cli.error("--pin requires --gear and a new --out")
