"""Fixed four-arm Claude comparison on 20 public search-v2 families."""

import argparse
import fcntl
import hashlib
import json
import os
from dataclasses import replace

from claude_pilot import BASE, OUT, RATES, ROOT, Account, model_fn

from hel.adapters.search_llm.agent import MODEL, PRICES
from hel.control.spend import SpendLimitReached, estimate_model_call
from hel.core.adapter import get_adapter
from hel.core.harness import compute_sha, load_harness
from hel.core.util import read_json, write_json
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import evaluate

PRIOR = 8.6436657
CAP = 1.35
G4 = "b3d627b2464e06c0783028a061d65cd400b5d6429a213ed2784635fec10627eb"
MODELS = {"h": "claude-haiku-5-5", "s": "claude-sonnet-5-5"}
PRICING = {MODELS["h"]: (0.1, 0.5), MODELS["s"]: (2.0, 10.0)}
ARMS = [f"hs_{m}_{h}" for m in MODELS for h in ("base", "g4")]
QUOTA = dict(
    broad_intent=3,
    exact_product=2,
    in_stock=1,
    material_class=1,
    multi_constraint=1,
    multi_variant=3,
    negative_constraint=3,
    price_limit=2,
    size_fit=1,
    vocabulary=3,
)


def sample(tasks):
    def rank(x):
        return hashlib.sha256(("sonnet-haiku-v1:" + x).encode()).digest()

    selected = []
    for category, n in QUOTA.items():
        families = sorted({t.family_id for t in tasks if t.category == category}, key=rank)
        for family in families[:n]:
            selected.append(
                min(
                    (t for t in tasks if t.family_id == family and t.category == category),
                    key=lambda t: rank(t.id),
                )
            )
    if len({t.family_id for t in selected}) != 20:
        raise ValueError("Incomplete sample")
    return sorted(selected, key=lambda t: rank(t.id))


class Comparison(Account):
    stages = ARMS
    prior_usd = PRIOR
    cap_usd = CAP
    pattern = "hs_*"

    def reserve(self, req):
        model = req["model"]
        if (
            self.stage not in self.stages
            or model != MODELS[self.stage.split("_")[1]]
            or len(json.dumps(req).encode()) > 90000
        ):
            raise SpendLimitReached("Unexpected request")
        bound = estimate_model_call(req, PRICING) + 4096 * PRICING[model][0] / 1e6
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior, spent = self.db.execute(
                """SELECT
              total(CASE WHEN stage NOT GLOB ? THEN coalesce(cost,bound) END),
            total(CASE WHEN stage GLOB ? THEN coalesce(cost,bound) END)
              FROM calls""",
                (self.pattern, self.pattern),
            ).fetchone()
            if (
                self.stopped
                or abs(prior - self.prior_usd) > 1e-8
                or spent + bound > self.cap_usd
                or prior + spent + bound > 10
            ):
                raise SpendLimitReached("Comparison reservation refused")
            return self.db.execute(
                "INSERT INTO calls(stage,model,bound,status) VALUES(?,?,?,?)",
                (self.stage, model, bound, "reserved"),
            ).lastrowid, bound


def variant(h, model):
    if h.yaml(MODEL)["model"] != MODELS["h"]:
        raise ValueError("Unexpected frozen model")
    files = {**h.files, MODEL: h.files[MODEL].replace(MODELS["h"], model)}
    return replace(h, files=files, sha=compute_sha(files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    os.environ["HEL_ROOT"] = str(ROOT)
    guard = (OUT / "hs.lock").open("a")
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    d = load_dataset("search-v2", "selection")
    tasks = sample(d.tasks)
    if not (OUT / "account.sqlite").is_file():
        raise ValueError("Missing pilot receipts")
    PRICES.update(PRICING)
    RATES.update(PRICING)
    adapter = get_adapter("search-llm")
    arms = {}
    for arm in ARMS:
        _, m, h = arm.split("_")
        sha = BASE if h == "base" else G4
        orig = load_harness(OUT / "gen4/store/harnesses" / sha)
        if orig.sha != sha:
            raise ValueError("Snapshot drift")
        arms[arm] = variant(orig, MODELS[m])
        if adapter.validate(arms[arm]):
            raise ValueError("Invalid arm")
    plan = dict(
        dataset=d.describe(),
        task_ids=[t.id for t in tasks],
        repeats=3,
        prior=PRIOR,
        cap=CAP,
        prices=PRICING,
        arms={a: h.sha for a, h in arms.items()},
    )
    path = OUT / "hs-plan.json"
    if path.exists() and read_json(path) != json.loads(json.dumps(plan)):
        raise ValueError("Comparison drift")
    if not path.exists():
        write_json(path, plan)
    print(len(tasks), "tasks", len(arms), "arms")
    if not args.live:
        return
    import anthropic

    key = next(
        s.split("=", 1)[1].strip().strip("\"'")
        for s in (ROOT / ".env").read_text().splitlines()
        if s.startswith("ANTHROPIC_API_KEY=")
    )
    client = anthropic.Anthropic(
        api_key=key, base_url="https://api.anthropic.com", max_retries=0, timeout=180
    )
    for repeat in range(3):
        for arm in ARMS if repeat % 2 == 0 else ARMS[::-1]:
            directory = OUT / arm
            directory.mkdir(exist_ok=True)
            out = directory / f"repeat-{repeat}.json"
            if out.exists():
                continue
            os.environ["HEL_ARTIFACTS"] = str(directory / "store")
            account = Comparison(OUT / "account.sqlite", arm)
            adapter.model_fn = model_fn(client, account)
            used = sum(
                v["usage_usd"] + v["unresolved_usd"]
                for k, v in account.summary().items()
                if k in ARMS
            )
            adapter.max_workers = max(1, min(10, int((CAP - used - 0.18) / 0.045)))
            rows = evaluate(arms[arm], d, tasks=tasks, repeat=repeat)
            if any(row.run.status != "ok" for row in rows):
                raise RuntimeError("Incomplete evaluation")
            write_json(
                out,
                [
                    dict(
                        task=t.task.id,
                        category=t.task.category,
                        critical=t.task.critical,
                        run=t.run.run_id,
                        success=t.score.success,
                        recall=t.score.recall,
                        mrr=t.score.mrr,
                        cost=t.run.cost_units,
                    )
                    for t in rows
                ],
            )
            print(
                arm, repeat, sum(t.score.success for t in rows), account.summary()[arm], flush=True
            )
            account.db.close()


if __name__ == "__main__":
    main()
