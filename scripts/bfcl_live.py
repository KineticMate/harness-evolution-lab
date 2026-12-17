"""HEL on a fixed BFCL Python subset. Return proposed calls, never execute them."""

import json
import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from hel.adapters.openai_live import send_once
from hel.control.campaign import Campaign
from hel.control.openai_budget import PricedRequest, price_request, receipt_from_response
from scripts.bfcl_cases import OUT, SHA, cases, grade, tools_for
from scripts.bfcl_common import PRICES, SOL, TERRA, digest, encode, save, sha

CAP = 10.0
BASE = (
    "Use the available functions to handle the user request. Provide all necessary calls "
    "with their arguments. If no function applies, do not call a tool."
)
MODELS = [TERRA, SOL]


def read(path):
    return json.loads(path.read_text())


def ask(db, key, model, prompt, case=None):
    if model not in MODELS:
        raise ValueError("Unapproved model")
    body = dict(
        model=model,
        store=False,
        service_tier="default",
        reasoning={"effort": "low"},
        max_output_tokens=768,
        input=prompt,
    )
    if case is not None:
        body.update(
            instructions=prompt,
            input=case["text"],
            tools=tools_for(case),
            parallel_tool_calls=True,
            tool_choice="auto",
        )
    sig = digest(body)
    path = OUT / "receipts" / (key + ".json")
    if path.exists():
        row = read(path)
        if row["signature"] != sig or row["receipt"]["evidence"] != digest(
            [sig, row["status"], row["calls"], row["proposal"]]
        ):
            raise ValueError("Replay drift")
        return row
    price = PRICES[model]
    req = PricedRequest(
        "bfcl", key, model, price.pricing_revision, len(encode(body).encode()) + 1024, 768
    )
    db.reserve(key, price_request(req, price))
    try:
        raw = send_once(body, timeout=120)
        receipt = receipt_from_response(req, price, raw)
        status = raw.get("status", "incomplete")
        calls = []
        proposal = ""
        for item in raw.get("output", []):
            if item.get("status", "completed") != "completed":
                status = "incomplete"
            if item["type"] == "function_call":
                try:
                    calls.append([item["name"], json.loads(item["arguments"])])
                except (KeyError, ValueError, TypeError):
                    status = "malformed"
            elif item["type"] == "message":
                for part in item["content"]:
                    if part["type"] == "refusal":
                        status = "refused"
                    elif part["type"] == "output_text":
                        proposal += part["text"]
            elif item["type"] != "reasoning":
                status = "unexpected"
        if not calls and not proposal.strip() and status == "completed":
            status = "empty"
        if case is not None:
            proposal = ""
        record = receipt.audit_data()
        record["evidence"] = digest([sig, status, calls, proposal])
        row = dict(signature=sig, receipt=record, status=status, calls=calls, proposal=proposal)
        save(path, row)
    except BaseException:
        db.unknown(key)
        raise
    db.commit(key, receipt.actual_usd, record)
    return row


def evaluate(case, row):
    if row["status"] != "completed":
        return row["status"]
    return grade(case, row["calls"])


def rank(rows):
    return (
        -sum(r["ok"] for r in rows),
        sum(r["error"] == "irrelevant_call" for r in rows),
        round(sum(r["usd"] for r in rows), 8),
    )


def run():
    data = cases()
    save(
        OUT / "manifest.json",
        dict(
            wheel=SHA,
            hashes={
                p.name: sha(p) for p in [Path(__file__), Path(__file__).with_name("bfcl_cases.py")]
            },
            cap=CAP,
            baseline=BASE,
            ids={k: [c["id"] for c in v] for k, v in data.items()},
            data=digest(data),
            prices=[asdict(PRICES[m]) for m in MODELS],
            rule="rank correct, fewer irrelevant calls, cost. Compare top mutation even if B wins.",
        ),
    )
    db = Campaign(OUT / "campaign.sqlite", CAP)
    if db.report()["stopped"] or db.report()["reserved_usd"]:
        raise RuntimeError("Review previous campaign charges")
    policies = {"B": BASE}
    rng = random.Random(231217)

    def one(job):
        phase, m, arm, c = job
        key = f"{phase}-{m}-{arm}-{c['id']}"
        row = ask(db, key, m, policies[arm], c)
        error = evaluate(c, row)
        return dict(
            key=key,
            model=m,
            arm=arm,
            case=c["id"],
            category=c["category"],
            error=error,
            ok=error == "ok",
            usd=row["receipt"]["actual_usd"],
        )

    def batch(phase, arms, models, split):
        jobs = []
        for m in models:
            tasks = data[split][:]
            rng.shuffle(tasks)
            for i, c in enumerate(tasks):
                jobs.extend((phase, m, a, c) for a in (arms if i % 2 == 0 else arms[::-1]))
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(one, jobs))
        save(OUT / (phase + ".json"), rows)
        print(phase, rank(rows), db.report()["spent_usd"], flush=True)
        return rows

    scores = {"B": batch("G0", ["B"], [TERRA], "dev")}
    parent = "B"
    for g in ("G1", "G2"):
        arms = []
        feedback = Counter(r["category"] + " " + r["error"] for r in scores[parent])
        for i, focus in enumerate(
            (
                "argument types and optional fields",
                "coverage of parallel calls",
                "when to abstain and tool selection",
            ),
            1,
        ):
            arm = f"{g}C{i}"
            prompt = (
                "Write only a replacement system instruction, under 80 words, for a "
                "function-calling assistant. No specific examples. Preserve the task. Improve "
                + focus
                + ". Current instruction: "
                + policies[parent]
                + "\nDevelopment results by category and failure: "
                + encode(feedback)
            )
            r = ask(db, "proposal-" + arm, SOL, prompt)
            patch = r["proposal"].strip()
            if (
                r["status"] == "completed"
                and 0 < len(patch) <= 850
                and patch not in policies.values()
            ):
                policies[arm] = patch
                arms.append(arm)
        if not arms:
            raise RuntimeError("No usable proposals")
        rows = batch(g, arms, [TERRA], "dev")
        for a in arms:
            scores[a] = [r for r in rows if r["arm"] == a]
        parent = min(scores, key=lambda a: rank(scores[a]))
        save(
            OUT / (g + "-selection.json"),
            dict(parent=parent, ranks={a: list(rank(v)) for a, v in scores.items()}),
        )
    best = min((a for a in scores if a != "B"), key=lambda a: rank(scores[a]))
    save(OUT / "lock.json", dict(dev_winner=parent, challenger=best, policies=policies))
    batch("test", ["B", best], MODELS, "test")


if __name__ == "__main__":
    if sys.argv[1:] != ["--go-10"]:
        raise SystemExit("Explicit approval required")
    run()
