"""Freeze, optimize, review and finally evaluate all Product Search controllers."""

import argparse
import os
import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path

from hel.core.harness import load_harness
from hel.core.util import canonical_json, read_json, sha256_file, write_json
from hel.evaluation.datasets import Dataset
from hel.evolution.family_gate import review_change
from scripts.p14_runtime import REPO
from scripts.p14b_lab import GEAR, SEEDS
from scripts.product_lab import ARMS, stage_product
from scripts.run_p14b import digest
from scripts.wands_eval import World
from scripts.wands_fixture import ARTIFACTS, load_panel
from scripts.wands_lab import ARCHIVE, FIXED, Discovery, WandsLab

DOC = REPO / "docs/research/wands-discovery"
BASE = "07d47179808f18a5aa6706effda79f36467e13e3193a896e74cab30bc6ffb3c5"


def protocol():
    inputs = [
        DOC / "method.md",
        ARCHIVE,
        ARTIFACTS / "catalog.json",
        ARTIFACTS / "lists.json",
        *sorted((ARTIFACTS / "data").glob("*.csv")),
    ]
    for root in ("hel", "scripts", "harnesses/search-agent"):
        inputs.extend(
            p
            for p in (REPO / root).rglob("*")
            if p.suffix in {".yaml", ".py", ".md"} and p.name != "wands_audit.py"
        )
    files = {str(f.relative_to(REPO)): sha256_file(f) for f in inputs}
    expected = read_json(ARCHIVE.parent / "wands-lock.json")["files"]
    if files["artifacts/external/catalog.json"] != expected["artifacts/external/catalog.json"]:
        raise ValueError("unexpected catalog")
    return dict(files=files, gear=GEAR, seeds=list(SEEDS), arms=[*ARMS, "ablation"])


def trial(out, code, arm, seed, dev, discovery):
    folder = out / arm / str(seed)
    folder.mkdir(parents=True)
    lab = WandsLab(arm, seed, dev, folder, discovery)
    hs = lab.plan(code, code.parent / f"{arm}-{seed}")
    if hs[0].sha != BASE or (arm == "fixed" and hs[-1].sha != FIXED):
        raise ValueError("control drift")
    charged = sum(lab.executions)
    if charged != sum(len(c.scored) for c in lab.caches.values()) or charged != sum(
        map(len, lab.disclosed.values())
    ):
        raise ValueError("invalid accounting")
    if arm == "gear" and read_json(folder / "controller.json")["evaluations_used"] != charged:
        raise ValueError("GEPA budget mismatch")
    history = {r["id"]: r for r in lab.history}
    write_json(folder / "slates.json", lab.slates)
    receipt = dict(
        arm=arm,
        seed=seed,
        controller=charged,
        charges=lab.executions,
        probe_requests=len(lab.probed) * len(discovery.tasks),
        probe_calls=sum(
            len(r.pools)
            for sha in lab.probed
            for r in discovery.world.observe(discovery.world.policies[sha], discovery.tasks)
        ),
        controller_calls=sum(b["calls"] for b in lab.blocks.values()),
        stop=lab.stop or "max_rounds",
    )
    write_json(folder / "receipt.json", receipt)
    rows = []
    for g, (key, h) in enumerate(zip(lab.champions, hs, strict=True)):
        block = lab.blocks[key]
        if len(block["scores"]) != len(dev.tasks):
            raise ValueError("partial checkpoint")
        step = (
            "start"
            if not g
            else "carry"
            if not lab.executions[g]
            else "retain"
            if key == lab.champions[g - 1]
            else history[key]["action"]
        )
        rows.append(
            dict(
                arm=arm,
                seed=seed,
                g=g,
                sha=h.sha,
                step=step,
                dev=lab.passes(block),
                charge=lab.executions[g],
            )
        )
    return rows, receipt


def promote(rows, world, anchors, validation):
    installed = load_harness(REPO / "harnesses/search-agent")
    panels = anchors + validation
    indices = {}

    def ranking(h):
        if h.sha not in indices:
            indices[h.sha] = {o.task.id: o.top for o in world.observe(h, panels)}
        return indices[h.sha]

    checks = []
    for r in rows:
        if r["g"] == 0:
            previous = installed
        elif r["step"] not in ("retain", "carry"):
            h = world.policies[r["sha"]]
            review = review_change(anchors, validation, ranking(previous), ranking(h))
            checks.append(dict(**r, prior=previous.sha, review=asdict(review)))
            if review.accepted:
                previous = h
        r["approved"] = previous.sha
    return checks


def freeze(out, gear, world):
    train = load_panel("train")
    discover = load_panel("discovery")
    tasks = train[:60]
    dev = Dataset("wands", "v1", "dev", digest([t.model_dump() for t in tasks]), ARTIFACTS, tasks)
    discovery = Discovery(world, discover)
    rows = []
    receipts = []
    with tempfile.TemporaryDirectory(dir=out) as temp:
        code = stage_product(gear, Path(temp), cap=16 * len(tasks))
        shutil.copyfile(REPO / "scripts/wands_worker.py", code / "scripts/p14_worker.py")
        for arm in (*ARMS, "ablation"):
            for seed in SEEDS:
                trial_rows, receipt = trial(out, code, arm, seed, dev, discovery)
                rows.extend(trial_rows)
                receipts.append(receipt)
                print(arm, seed, [r["step"] for r in trial_rows], world.stats(), flush=True)
    write_json(out / "receipts.json", receipts)
    write_json(out / "probes.json", discovery.receipts)
    write_json(out / "raw.json", rows)
    training = world.stats()
    checks = promote(rows, world, discover + tasks, train[60:])
    write_json(out / "gate.json", checks)
    write_json(out / "locked.json", rows)
    hashes = sorted({r[k] for r in rows for k in ("sha", "approved")})
    write_json(out / "policies.json", {sha: world.policies[sha].files for sha in hashes})
    lock = {
        p: sha256_file(out / p)
        for p in [
            "protocol.json",
            "raw.json",
            "probes.json",
            "locked.json",
            "gate.json",
            "policies.json",
            "receipts.json",
        ]
    }
    write_json(out / "lock.json", lock)
    print("locked", digest(lock), len(hashes), flush=True)
    return hashes, training, world.stats()


def evaluate(out, world, hashes):
    with (out / "rankings.jsonl").open("x") as f:
        for panel in ("final", "original", "all"):
            tasks = load_panel(panel)
            for sha in hashes:
                for r in world.observe(world.policies[sha], tasks):
                    f.write(
                        canonical_json(
                            dict(panel=panel, id=r.task.id, sha=sha, top=r.top, pools=r.pools)
                        )
                        + "\n"
                    )
            print(panel, world.stats(), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPO / "artifacts/wands/study")
    parser.add_argument("--gear", type=Path, default=REPO / "artifacts/wands/upstream")
    parser.add_argument("--pin")
    args = parser.parse_args()
    settings = protocol()
    if not args.pin:
        print(digest(settings))
        return
    if args.pin != digest(settings):
        raise ValueError("protocol drift")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "protocol.json", settings)
    os.environ["HEL_ARTIFACTS"] = str(out / "store")
    world = World()
    hashes, training, gate = freeze(out, args.gear.resolve(), world)
    if digest(protocol()) != args.pin:
        raise ValueError("changed during study")
    evaluate(out, world, hashes)
    for name, value in read_json(out / "lock.json").items():
        if sha256_file(out / name) != value:
            raise ValueError("unlocked results")
    write_json(
        out / "run.json",
        dict(
            pin=args.pin,
            training=training,
            through_review=gate,
            total=world.stats(),
            rankings_sha256=sha256_file(out / "rankings.jsonl"),
            provider_calls=0,
        ),
    )


if __name__ == "__main__":
    main()
