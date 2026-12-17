"""Audit BFCL comparison with no network calls. Pair by task across repetitions."""

import json
import sqlite3
from collections import Counter
from decimal import Decimal

from scripts.bfcl_cases import CATEGORIES
from scripts.bfcl_four import CAP, OUT, REPS, SOL, TERRA, api, main


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def verify():
    used = main()
    with sqlite3.connect(f"file:{OUT}/campaign.sqlite?mode=ro", uri=True) as db:
        check(db.execute("pragma integrity_check").fetchone() == ("ok",), "ledger")
        records = db.execute(
            "select request_id,state,reserved_usd,actual_usd,receipt_json from campaign_entries"
        ).fetchall()
    held = Decimal(0)
    if (OUT / "resume.sqlite").exists():
        missing = [row for row in records if row[1] == "unknown"]
        check(
            len(missing) == 1 and missing[0][0] == "test2-gpt-6.2-sol-R32-irrelevance_153",
            "unexpected unknown",
        )
        held = Decimal(str(missing[0][2]))
        records.remove(missing[0])
        with sqlite3.connect(f"file:{OUT}/resume.sqlite?mode=ro", uri=True) as db:
            extra = db.execute(
                "select request_id,state,reserved_usd,actual_usd,receipt_json from campaign_entries"
            ).fetchall()
        check(len(extra) == 1 and extra[0][0] == missing[0][0], "wrong recovery")
        records.extend(extra)
    ids = set()
    cost = {}
    models = Counter()
    for key, state, bound, actual, raw in records:
        check(state == "committed" and actual <= bound and used[key] == actual, key)
        receipt = json.loads(raw)
        check(receipt == api.read(OUT / "receipts" / (key + ".json"))["receipt"], key)
        req = receipt["request"]
        m = req["model"]
        check(req["request_id"] == key and m in (TERRA, SOL), key)
        check(receipt["response_id"] not in ids, key)
        ids.add(receipt["response_id"])
        u = receipt["usage"]
        price = (
            (
                Decimal(u["input_tokens"])
                - Decimal(".95") * u["cached_input_tokens"]
                + 5 * u["output_tokens"]
            )
            * (1 if m == TERRA else 2)
            / 1000000
        )
        check(abs(price - Decimal(str(actual))) < Decimal("1e-10"), key)
        cost[key] = price
        models[m] += price
    check(set(cost) == set(used) == {p.stem for p in (OUT / "receipts").glob("*.json")}, "schedule")
    check(sum(cost.values()) + held <= Decimal(str(CAP)), "cap")
    return cost, models, held


def paired(rows, model, base, arm):
    def scores(a):
        s = Counter()
        for row in rows:
            if row["arm"] == a and row["model"] == model:
                s[row["case"]] += int(row["ok"])
        return s

    b, c = scores(base), scores(arm)
    check(set(b) == set(c) and len(b) == 100, "pairs")
    differences = [c[k] - b[k] for k in b]
    wins = sum(d > 0 for d in differences)
    losses = sum(d < 0 for d in differences)
    # Exact sign randomization, flipping all repeats within a task together.
    pdf = Counter({0: 1})
    for d in differences:
        nxt = Counter()
        for x, n in pdf.items():
            nxt[x + d] += n
            nxt[x - d] += n
        pdf = nxt
    p = sum(n for x, n in pdf.items() if abs(x) >= abs(sum(differences))) / sum(pdf.values())
    return wins, losses, p


def report():
    cost, models, held = verify()
    total = sum(cost.values())
    lines = [
        "# BFCL v4 · four-arm comparison",
        "",
        f"{len(cost)} OpenAI receipts. USD {total:f} of {CAP}. "
        "Usage at pinned prices before credits and tax.",
        f"Interrupted TLS handshake reserved USD {held:f}. "
        f"Conservative total USD {total + held:f}, including the completed replacement.",
        f"Terra USD {models[TERRA]:f}. Sol USD {models[SOL]:f}.",
        "",
        "100 development and 100 held-out questions, 25 per category in each set. "
        "No pilot question, ID or tool name reused. Custom single-turn sample with a bias toward "
        "short tool lists. No tools executed. Python AST grading, or zero calls for irrelevance. "
        "This is not a leaderboard score.",
        "",
        "Sol proposes two instructions per family per round. R samples independent rewrites "
        "with shuffled objectives. P and F inherit their best previous family prompt and aggregate "
        "error counts. F also varies a hand-coded schema router, validator and one retry policy. "
        "Terra evaluates DEV. Selection by accuracy, fewer false calls and inference cost, "
        "excluding baseline. Both models run all four locked policies twice.",
        "",
        "## Development",
        "",
        "| Stage | Candidate | Correct / 100 | Retries | USD incl. proposal |",
        "|---|---|---:|---:|---:|",
    ]
    accounted = Decimal(0)
    for g in range(4):
        rows = api.read(OUT / f"G{g}.json")
        for a in sorted(set(r["arm"] for r in rows)):
            group = [r for r in rows if r["arm"] == a]
            amount = sum(
                cost[r["key"]] + cost.get(r["key"] + "-retry", 0) for r in group
            ) + cost.get("proposal-" + a, 0)
            accounted += amount
            lines.append(
                f"| G{g} | {a} | {sum(r['ok'] for r in group)} | "
                f"{sum(r['retry'] for r in group)} | {amount:f} |"
            )
    lines += [
        "",
        f"Development USD {accounted:f}. Held-out USD {total - accounted:f}.",
        "",
        "## Held-out results",
        "",
        "| Model | Arm | Run 1 | Run 2 | Simple | Multiple | Parallel | "
        "Irrelevance | Total | USD |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    arms = ["B", *(api.read(OUT / "lock.json")["best"][a] for a in "RPF")]
    runs = [api.read(OUT / f"test{i}.json") for i in range(1, REPS + 1)]
    rows = sum(runs, [])
    notes = []
    for model in (TERRA, SOL):
        for a in arms:

            def subset(data, arm=a, m=model):
                return [r for r in data if r["model"] == m and r["arm"] == arm]

            group = subset(rows)
            check(len(group) == 200, "incomplete")
            amount = sum(cost[r["key"]] + cost.get(r["key"] + "-retry", 0) for r in group)
            accounted += amount
            counts = [sum(r["ok"] for r in subset(run)) for run in runs]
            cats = [sum(r["ok"] for r in group if r["category"] == cat) for cat in CATEGORIES]
            vals = [model, a, *counts, *cats, f"{sum(counts)}/200", f"{amount:f}"]
            lines.append("| " + " | ".join(map(str, vals)) + " |")
            retries = [r for r in group if r["retry"]]
            if a.startswith("F"):
                fixes = sum(r["initial"] != "ok" and r["ok"] for r in retries)
                breaks = sum(r["initial"] == "ok" and not r["ok"] for r in retries)
                notes.append(
                    f"* {model} {a} retried {len(retries)} times, fixed {fixes}, broke {breaks}."
                )
            if a != "B":
                w, losses, p = paired(rows, model, "B", a)
                notes.append(
                    f"* {model} {a} vs B — {w} improved, {losses} declined, "
                    f"{100 - w - losses} tied, p={p:.4f}."
                )
        for comparator in arms[1:3]:
            w, losses, p = paired(rows, model, comparator, arms[-1])
            notes.append(
                f"* {model} {arms[-1]} vs {comparator} — {w} improved, {losses} declined, "
                f"{100 - w - losses} tied, p={p:.4f}."
            )
    check(accounted == total, "unallocated cost")
    lines += [
        "",
        "Run counts out of 100, category counts out of 50. "
        "Two-sided paired permutation test per task, keeping repeats together. "
        "Exploratory p-values without adjustment for multiple tests.",
        "",
        *notes,
        "",
        "## Reproduction",
        "",
        "Run `python -m scripts.bfcl_four_report` with the original "
        "receipts and pinned BFCL wheel. Network calls are disabled during replay. "
        "See lock.json for prompts, G*-selection.json for ranks and "
        "manifest.json for input hashes.",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    result = report()
    (OUT / "report.md").write_text(result)
    print(result)
