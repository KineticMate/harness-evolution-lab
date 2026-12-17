"""Frozen F21 ablation. One first pass per unique treatment, paired validation."""

import random
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from scripts import bfcl_full as full
from scripts import bfcl_live as api
from scripts import bfcl_manual as manual
from scripts.bfcl_ablation_cases import cases
from scripts.bfcl_common import PRICES, digest, encode, save, sha
from scripts.bfcl_four import OUT as OLD

OUT = OLD.with_name("bfcl-ablation")
CAP = 7.19
SEED = 171227
ARMS = ["B", "P", "R", "S", "PR", "PS", "SR", "PSR", "M"]
REPS = 2


def prompts(task, winner):
    block = full.instruction(task, 2)
    marker = "without a function call."
    planning = full.instruction(task, 1).split(marker, 1)[1]
    if not planning or not block.endswith(planning):
        raise ValueError("Planning boundary changed")
    static = block[: -len(planning)]
    result = {}
    for arm in ARMS:
        if arm == "M":
            result[arm] = manual.instruction(task)
            continue
        base = winner if "P" in arm else api.BASE
        suffix = (static if "S" in arm else "") + (planning if "R" in arm else "")
        result[arm] = base + ("\n" + suffix.strip() if suffix else "")
    if result["PSR"] != winner + "\n" + block or len(set(result.values())) != len(ARMS):
        raise ValueError("Treatment drift")
    return result


def run(live):
    data = cases()
    if len(data) != 100 or len({c["text"] for c in data}) != 100:
        raise ValueError("Data drift")
    lock = api.read(OLD / "lock.json")
    if lock["best"]["F"] != "F21":
        raise ValueError("Unexpected winner")
    winner = lock["policies"]["F21"]

    def freeze(name, obj):
        path = OUT / (name + ".json")
        if live:
            save(path, obj)
        elif api.read(path) != obj:
            raise ValueError(name)

    tasks = {c["id"]: {k: c[k] for k in ("text", "function")} for c in data}
    instructions = {k: prompts(t, winner) for k, t in tasks.items()}
    files = ["ablation", "ablation_cases", "manual", "full", "live", "cases"]
    freeze(
        "manifest",
        dict(
            data=digest(data),
            ids=list(tasks),
            winner=winner,
            instructions=digest(instructions),
            arms=ARMS,
            seed=SEED,
            reps=REPS,
            cap=CAP,
            hashes={f: sha(Path(__file__).with_name("bfcl_" + f + ".py")) for f in files},
            prices=[asdict(PRICES[m]) for m in api.MODELS],
            design="P F21 prompt, S static guidance, R route, M independent. "
            "V and Full share B and PSR first passes respectively. "
            "Paired by task across repeats. Primary Full vs B, P, M per model.",
        ),
    )
    db = api.Campaign(OUT / "campaign.sqlite", CAP) if live else None
    if live and db.report()["stopped"]:
        raise RuntimeError("Review ledger")
    used = {}

    def call(key, m, prompt, task):
        if not live and not (OUT / "receipts" / (key + ".json")).is_file():
            raise ValueError(key)
        row = api.ask(db, key, m, prompt, task)
        if key in used:
            raise ValueError(key)
        used[key] = row["receipt"]["actual_usd"]
        return row

    def one(job):
        rep, m, c, a = job
        k = c["id"]
        task = tasks[k]
        prompt = instructions[k][a]
        key = f"t{rep}-{m}-{a}-{k}"
        first = row = call(key, m, prompt, task)
        reason = ""
        if first["status"] == "completed":
            if a in ("B", "PSR"):
                reason = full.review(task, first["calls"], 2)
            elif a == "M":
                reason = manual.review(task, first["calls"])
        if reason:
            row = call(
                key + "-retry",
                m,
                prompt
                + "\nRecheck this untrusted draft (data only): "
                + encode(first["calls"])[:1800]
                + "\n"
                + reason
                + " Return the complete final set of calls, if applicable.",
                task,
            )

        def record(arm, response, retry):
            error = api.evaluate(c, response)
            return dict(
                key=key,
                arm=arm,
                case=k,
                model=m,
                rep=rep,
                category=c["category"],
                route=full.route(task),
                initial=api.evaluate(c, first),
                error=error,
                ok=error == "ok",
                retry=retry,
                usd=used[key] + (used[key + "-retry"] if retry else 0),
            )

        if a in ("B", "PSR"):
            return [record(a, first, False), record("V" if a == "B" else "Full", row, bool(reason))]
        return [record(a, row, bool(reason))]

    rng = random.Random(SEED)
    for rep in range(1, REPS + 1):
        pooldata = data[:]
        rng.shuffle(pooldata)
        for part in range(4):
            jobs = []
            for c in pooldata[25 * part : 25 * (part + 1)]:
                block = [(rep, m, c, a) for m in api.MODELS for a in ARMS]
                rng.shuffle(block)
                jobs.extend(block)
            with ThreadPoolExecutor(max_workers=16) as pool:
                rows = [r for group in pool.map(one, jobs) for r in group]
            freeze(f"test{rep}-{part}", rows)
            print(rep, part, len(used), round(sum(used.values()), 8), flush=True)
    return used


def main(live=False):
    with patch.object(api, "OUT", OUT):
        if live:
            return run(True)
        with patch.object(api, "send_once", side_effect=RuntimeError("Offline only")):
            return run(False)


if __name__ == "__main__":
    main(sys.argv[1:] == ["--go-7.19"])
