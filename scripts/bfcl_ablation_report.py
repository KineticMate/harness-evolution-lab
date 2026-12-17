"""Receipt-only BFCL component comparison. Costs for shared passes count once."""

import json
import sqlite3
from collections import Counter
from decimal import Decimal

from scripts.bfcl_ablation import CAP, OUT, REPS, api, main
from scripts.bfcl_cases import CATEGORIES
from scripts.bfcl_common import SOL, TERRA
from scripts.bfcl_four_report import check, paired

LABELS = {
    "B": "Baseline",
    "P": "F21 prompt",
    "R": "Routing",
    "V": "Validation",
    "S": "Static guidance",
    "PR": "Prompt + routing",
    "PS": "Prompt + static",
    "SR": "Static + routing",
    "PSR": "Full before validation",
    "Full": "Full F21",
    "M": "Independent fixed design",
}


def verify():
    used = main()
    cost = {}
    models = Counter()
    ids = set()
    with sqlite3.connect(f"file:{OUT}/campaign.sqlite?mode=ro", uri=True) as db:
        check(db.execute("pragma integrity_check").fetchone() == ("ok",), "ledger")
        records = db.execute(
            "select request_id,state,reserved_usd,actual_usd,receipt_json from campaign_entries"
        ).fetchall()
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
    check(sum(cost.values()) <= Decimal(str(CAP)), "cap")
    return cost, models


def holm(values):
    result = {}
    highest = 0
    for i, k in enumerate(sorted(values, key=values.get)):
        highest = max(highest, (len(values) - i) * values[k])
        result[k] = min(1, highest)
    return result


def report():
    cost, models = verify()
    total = sum(cost.values())
    rows = [
        row
        for i in range(1, REPS + 1)
        for j in range(4)
        for row in api.read(OUT / f"test{i}-{j}.json")
    ]
    check(len(rows) == len(LABELS) * 400, "incomplete")
    check(
        len({(r["model"], r["case"], r["arm"], r["rep"]) for r in rows}) == len(rows), "duplicate"
    )
    lines = [
        "# F21 · BFCL v4 component study",
        "",
        f"{len(cost)} OpenAI receipts. USD {total:f} of {CAP}. "
        "Token usage at pinned prices before credits and tax.",
        f"Terra USD {models[TERRA]:f}. Sol USD {models[SOL]:f}.",
        "",
        "100 new single-turn questions with 25 per category. No overlap of IDs, exact questions "
        "or normalized tool names with the two earlier samples. Python AST grading or zero "
        "calls for irrelevant tools. No tools executed. Custom sample, no leaderboard claim.",
        "",
        "P replaces the baseline with the frozen F21 instruction. S adds static guidance on "
        "schema and applicability. R adds the planning sentence chosen from the request and "
        "tool schema. V applies the F21 validator and at most one retry to B. Full applies "
        "the same validator to PSR. M was written independently by a separate AI agent "
        "without seeing other policies or results and can retry abstentions.",
        "",
        "V shares first passes with B. Full shares first passes with PSR. "
        "The table gives standalone cost, so overlapping rows cannot be summed. "
        "Repetitions reuse the same 100 questions. Category scores out of 50, runs out of 100.",
        "",
        "| Model | Arm | Run 1 | Run 2 | Simple | Multiple | Parallel | Irrelevance | "
        "Total | Retries | Fixed | Broken | USD |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    accounted = Decimal(0)
    scores = {}
    for m in api.MODELS:
        for a, label in LABELS.items():
            group = [r for r in rows if r["arm"] == a and r["model"] == m]
            check(len(group) == 200, a)
            base = sum(cost[r["key"]] for r in group)
            extra = sum(cost[r["key"] + "-retry"] for r in group if r["retry"])
            accounted += extra + (0 if a in ("V", "Full") else base)
            runs = [sum(r["ok"] for r in group if r["rep"] == i) for i in (1, 2)]
            cats = [sum(r["ok"] for r in group if r["category"] == cat) for cat in CATEGORIES]
            scores[m, a] = sum(runs)
            fixes = sum(r["initial"] != "ok" and r["ok"] for r in group)
            breaks = sum(r["initial"] == "ok" and not r["ok"] for r in group)
            vals = [
                m,
                a + " " + label,
                *runs,
                *cats,
                f"{sum(runs)}/200",
                sum(r["retry"] for r in group),
                fixes,
                breaks,
                f"{base + extra:f}",
            ]
            lines.append("| " + " | ".join(map(str, vals)) + " |")
    check(accounted == total, "unallocated cost")
    lines += [
        "",
        "## Full F21 paired comparisons",
        "",
        "Counts are tasks gained, lost and tied across both runs. Two-sided sign "
        "randomization flips the two repeats together. Holm adjustment covers the six "
        "primary comparisons. Other contrasts are exploratory.",
        "",
        "| Model | Comparator | Delta pp | Wins | Losses | Ties | p | Holm p |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    comparisons = {
        (m, a): paired(rows, m, a, "Full")
        for m in api.MODELS
        for a in ("B", "P", "M", "R", "V", "PR", "PS", "SR", "PSR")
    }
    adj = holm({k: v[2] for k, v in comparisons.items() if k[1] in ("B", "P", "M")})
    for (m, a), (w, loss, p) in comparisons.items():
        delta = (scores[m, "Full"] - scores[m, a]) / 2
        corrected = f"{adj[m, a]:.6g}" if (m, a) in adj else "—"
        lines.append(
            f"| {m} | {a} | {delta:+.1f} | {w} | {loss} | {100 - w - loss} | "
            f"{p:.6g} | {corrected} |"
        )
    lines += [
        "",
        "## Mean component effects before validation",
        "",
        "Percentage point change, averaged over four matched settings of the other components. "
        "These descriptive contrasts include sampling noise.",
        "",
    ]
    for m in api.MODELS:
        for component, pairs in {
            "P": [("B", "P"), ("R", "PR"), ("S", "PS"), ("SR", "PSR")],
            "S": [("B", "S"), ("R", "SR"), ("P", "PS"), ("PR", "PSR")],
            "R": [("B", "R"), ("P", "PR"), ("S", "SR"), ("PS", "PSR")],
        }.items():
            effect = sum(scores[m, b] - scores[m, a] for a, b in pairs) / 8
            lines.append(f"* {m} {component} {effect:+.3f} pp")
    lines += [
        "",
        "## Sensitivity to empty answers",
        "",
        "Post hoc only. Count an empty completed output as abstention on irrelevant tasks. "
        "All arms use this alternative rule here. Unlisted scores are unchanged.",
        "",
    ]
    for m in api.MODELS:
        for a in LABELS:
            empty = sum(
                r["model"] == m
                and r["arm"] == a
                and r["category"] == "irrelevance"
                and r["error"] == "empty"
                for r in rows
            )
            if empty:
                adjusted = scores[m, a] + empty
                lines.append(f"* {m} {a} gains {empty} for {adjusted}/200.")
    lines += [
        "",
        "## Replay",
        "",
        "Run `python -m scripts.bfcl_ablation_report` with the "
        "original receipts, BFCL wheel and prior lock. API transport is disabled during replay.",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    result = report()
    (OUT / "report.md").write_text(result)
    print(result)
