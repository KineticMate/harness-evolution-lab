"""One fixed P13–P15 run, on exposed DEV families with separate evaluator wording."""

import argparse
import csv
import os
import shutil
import tempfile
from pathlib import Path

import yaml

from hel.adapters.search.policies import RETRIEVAL
from hel.core.harness import Harness, compute_sha
from hel.core.types import HarnessManifest
from hel.core.util import canonical_json, read_json, sha256_file, write_json
from hel.evaluation.datasets import Dataset
from hel.evolution.execution_search import Diagnosis, execution_edits
from hel.evolution.patcher import materialize
from scripts.intents_lab import IntentDiscovery, IntentLab
from scripts.p14_runtime import REPO
from scripts.p14b_lab import SEEDS
from scripts.product_lab import ARMS, stage_product
from scripts.run_p14b import digest
from scripts.run_wands import BASE, promote, protocol, trial
from scripts.run_wands import DOC as PRIOR
from scripts.wands_eval import World
from scripts.wands_fixture import ARTIFACTS, load_panel

DOC = REPO / "docs/research/wands-intents"


def development(tasks):
    """Render one alternative per family. No candidate receives the source parts."""
    sources = read_json(ARTIFACTS / "lists.json")
    queries = {t.id: t.query for t in load_panel("all")}
    result = []
    i = 0
    for t in tasks:
        if t.category == "single":
            result.append(t)
            continue
        a, b, c = (queries["q" + key] for key in sources[int(t.id[1:])])
        words = (
            t.query,
            f"I need {a} and {b} and {c}",
            f"{a} plus {b} as well as {c}",
            f"Please find {a}. I also need {b}. Show me {c}.",
        )
        result.append(t.model_copy(update={"query": words[i % 4]}))
        i += 1
    return result


def compare_policies(world, rows):
    """Old G5 and fixed diagnostic policies do not participate in selection."""
    old = read_json(DOC / "prior.json")
    prior = [
        r["sha"]
        for r in csv.DictReader((PRIOR / "results.csv").open())
        if r["arm"] == "current" and r["g"] == "5"
    ]
    if len(prior) != len(SEEDS) or set(old) != set(prior):
        raise ValueError("invalid legacy control")
    for sha, files in old.items():
        if sha != compute_sha(files):
            raise ValueError("changed historical policy")
        world.policies[sha] = Harness(
            ARTIFACTS,
            HarnessManifest.model_validate(yaml.safe_load(files["harness.yaml"])),
            files,
            sha,
        )
    refs = {"prior": prior}
    base = world.policies[BASE]
    edits = execution_edits(base, Diagnosis(2, 0, 2, 0, 0))
    for split in ("intent", "catalog"):
        for merge in ("round_robin", "adaptive", "protected"):
            name = f"{split}-4-{merge}"
            p = materialize(base, edits[name])
            if not p.ok:
                raise ValueError(p.errors)
            h = p.harness
            if h.yaml(RETRIEVAL)["execution"]["split"] != split:
                raise ValueError("wrong control")
            world.policies.setdefault(h.sha, h)
            refs[name] = [h.sha] * len(SEEDS)
    return refs


def freeze(out, gear, world):
    train = load_panel("train")
    original = load_panel("discovery")
    tasks = development(train[:60])
    sample = development(original)
    dev = Dataset("wands", "v2", "dev", digest([t.model_dump() for t in tasks]), ARTIFACTS, tasks)
    discovery = IntentDiscovery(world, sample)
    rows = []
    receipts = []
    with tempfile.TemporaryDirectory(dir=out) as temp:
        code = stage_product(gear, Path(temp), cap=16 * len(tasks))
        shutil.copyfile(REPO / "scripts/wands_worker.py", code / "scripts/p14_worker.py")
        for arm in (*ARMS, "ablation"):
            for seed in SEEDS:
                trial_rows, receipt = trial(
                    out, code, arm, seed, dev, discovery, lab_class=IntentLab
                )
                rows.extend(trial_rows)
                receipts.append(receipt)
                print(arm, seed, [r["step"] for r in trial_rows], world.stats(), flush=True)
    write_json(out / "receipts.json", receipts)
    write_json(out / "probes.json", discovery.receipts)
    write_json(out / "raw.json", rows)
    training = world.stats()
    anchors = original + train[:60]
    aliases = [
        new.model_copy(update={"id": "extra-" + new.id})
        for prev, new in zip(anchors, sample + tasks, strict=True)
        if prev.query != new.query
    ]
    checks = promote(rows, world, anchors + aliases, train[60:])
    write_json(out / "gate.json", checks)
    write_json(out / "locked.json", rows)
    refs = compare_policies(world, rows)
    write_json(out / "references.json", refs)
    hashes = sorted(
        {r[k] for r in rows for k in ("sha", "approved")}
        | {s for ids in refs.values() for s in ids}
    )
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
            "references.json",
        ]
    }
    write_json(out / "lock.json", lock)
    print("locked", digest(lock), len(hashes), flush=True)
    return hashes, training, world.stats()


def evaluate(out, world, hashes):
    from scripts.intents_fixture import load_panel as new_panel

    with (out / "rankings.jsonl").open("x") as f:
        for panel in ("fresh", "final", "original", "all"):
            tasks = new_panel(panel) if panel == "fresh" else load_panel(panel)
            for sha in hashes:
                for r in world.observe(world.policies[sha], tasks):
                    f.write(
                        canonical_json(
                            dict(panel=panel, id=r.task.id, sha=sha, top=r.top, pools=r.pools)
                        )
                        + "\n"
                    )
            print(panel, world.stats(), flush=True)


def settings():
    p = protocol()
    for path in (DOC / "prior.json", DOC / "method.md", PRIOR / "results.csv"):
        p["files"][str(path.relative_to(REPO))] = sha256_file(path)
    # Independent audit scripts never participate in selection.
    p["files"].pop("scripts/intents_audit.py", None)
    return p


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPO / "artifacts/wands/intents")
    parser.add_argument("--gear", type=Path, default=REPO / "artifacts/wands/upstream")
    parser.add_argument("--pin")
    args = parser.parse_args()
    plan = settings()
    if not args.pin:
        print(digest(plan))
        return
    if args.pin != digest(plan):
        raise ValueError("protocol drift")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "protocol.json", plan)
    os.environ["HEL_ARTIFACTS"] = str(out / "store")
    world = World()
    hashes, training, gate = freeze(out, args.gear.resolve(), world)
    if digest(settings()) != args.pin:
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
