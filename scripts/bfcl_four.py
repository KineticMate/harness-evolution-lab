"""Fresh BFCL study. Default to receipt-only replay."""

import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from scripts import bfcl_live as api
from scripts.bfcl_cases import OUT as PILOT
from scripts.bfcl_common import PRICES, SOL, TERRA, digest, encode, save, sha
from scripts.bfcl_fresh import cases

OUT = PILOT.with_name("bfcl-four")
CAP = 9.63
ARMS = ["R", "P", "F"]
REPS = 2
SEED = 171226
FOCUS = [
    "schema types and optional arguments",
    "coverage vs unnecessary tool use",
    "parallel vs batched operations",
    "matching the operation precisely",
    "checking prerequisites",
    "preserving wording and units",
]


def run(live=False):
    from scripts import bfcl_full as full

    data = cases()

    def freeze(name, value):
        path = OUT / (name + ".json")
        if live:
            save(path, value)
        elif api.read(path) != value:
            raise ValueError(f"Replay mismatch: {name}")

    freeze(
        "manifest",
        dict(
            data=digest(data),
            ids={s: [c["id"] for c in v] for s, v in data.items()},
            seed=SEED,
            reps=REPS,
            cap=CAP,
            prices=[asdict(PRICES[m]) for m in api.MODELS],
            hashes={
                p.name: sha(p)
                for p in (
                    Path(__file__),
                    Path(full.__file__),
                    Path(api.__file__),
                    Path(__file__).with_name("bfcl_fresh.py"),
                    Path(__file__).with_name("bfcl_cases.py"),
                )
            },
            rule=(
                "Terra DEV. Best nonbaseline per family by correct, fewer irrelevant calls, "
                "lower inference cost. Fixed G1-G3 with two candidates each. "
                "Paired test both models twice."
            ),
        ),
    )
    db = api.Campaign(OUT / "campaign.sqlite", CAP) if live else None
    if live and (db.report()["stopped"] or db.report()["reserved_usd"]):
        raise RuntimeError("Review ledger")
    used = {}

    def call(key, m, prompt, task=None):
        if not live and not (OUT / "receipts" / (key + ".json")).is_file():
            raise ValueError(key)
        row = api.ask(db, key, m, prompt, task)
        if key in used:
            raise ValueError("Duplicate key")
        used[key] = row["receipt"]["actual_usd"]
        return row

    policies = {"B": api.BASE}

    def one(job):
        phase, m, a, c = job
        key = f"{phase}-{m}-{a}-{c['id']}"
        task = {k: c[k] for k in ("text", "function")}
        prompt = policies[a]
        variant = int(a[1]) if a.startswith("F") else 0
        if variant:
            prompt += "\n" + full.instruction(task, variant)
        first = row = call(key, m, prompt, task)
        if variant and first["status"] == "completed":
            reason = full.review(task, first["calls"], variant)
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
        error = api.evaluate(c, row)
        return dict(
            key=key,
            arm=a,
            model=m,
            case=c["id"],
            category=c["category"],
            ok=error == "ok",
            error=error,
            initial=api.evaluate(c, first),
            retry=row is not first,
            usd=used[key] + used.get(key + "-retry", 0),
        )

    rng = random.Random(SEED)

    def batch(phase, arms, split="dev"):
        jobs = []
        for m in [TERRA] if split == "dev" else api.MODELS:
            tasks = data[split][:]
            rng.shuffle(tasks)
            for i, c in enumerate(tasks):
                j = i % len(arms)
                jobs.extend((phase, m, a, c) for a in arms[j:] + arms[:j])
        with ThreadPoolExecutor(max_workers=16) as pool:
            rows = list(pool.map(one, jobs))
        freeze(phase, rows)
        scores = {a: [r for r in rows if r["arm"] == a] for a in arms}
        print(
            phase,
            {a: -api.rank(v)[0] for a, v in scores.items()},
            round(sum(used.values()), 8),
            flush=True,
        )
        return scores

    random_focus = random.Random(SEED).sample(FOCUS, len(FOCUS))
    scores = batch("G0", ["B"])
    best = dict.fromkeys(ARMS, "B")
    for g in range(1, 4):
        new = []
        for family in ARMS:
            parent = "B" if family == "R" else best[family]
            for i in range(2):
                a = f"{family}{g}{i + 1}"
                focus = (random_focus if family == "R" else FOCUS)[(g - 1) * 2 + i]
                p = (
                    "Write only one revised general function calling system instruction "
                    "under 90 words. No examples. Preserve intent. Focus on "
                    + focus
                    + ". Original: "
                    + policies[parent]
                )
                if family != "R":
                    p += "\nDevelopment counts by category and failure: " + encode(
                        Counter(r["category"] + " " + r["error"] for r in scores[parent])
                    )
                if family == "F":
                    p += (
                        "\nA separate schema router and validation layer will also check the calls."
                    )
                proposal = call("proposal-" + a, SOL, p)
                text = proposal["proposal"].strip()
                if not text or len(text) > 1200 or proposal["status"] != "completed":
                    raise ValueError(a)
                policies[a] = text
                new.append(a)
        freeze(f"G{g}-policies", policies)
        scores.update(batch(f"G{g}", new))
        best = {
            f: min((a for a in scores if a.startswith(f)), key=lambda a: api.rank(scores[a]))
            for f in ARMS
        }
        freeze(
            f"G{g}-selection",
            dict(best=best, ranks={a: list(api.rank(v)) for a, v in scores.items()}),
        )
    freeze("lock", dict(best=best, policies=policies))
    for rep in range(1, REPS + 1):
        batch(f"test{rep}", ["B", *best.values()], "test")
    return used


def main(live=False):
    with patch.object(api, "OUT", OUT):
        if live:
            return run(True)
        with patch.object(api, "send_once", side_effect=RuntimeError("Offline only")):
            return run()


if __name__ == "__main__":
    main(sys.argv[1:] == ["--go-9.63"])
