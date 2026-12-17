"""Reconcile BFCL v4 charges and paired decisions from persisted responses only."""

import math
import sqlite3
from collections import Counter
from decimal import Decimal
from unittest.mock import patch

from scripts import bfcl_live as experiment
from scripts.bfcl_cases import CATEGORIES, OUT, SHA, cases
from scripts.bfcl_common import PRICES, SOL, TERRA, digest
from scripts.bfcl_live import CAP, MODELS, read


def require(cond, why):
    if not cond:
        raise ValueError(why)


def paired(b, c):
    require(set(b) == set(c) and len(c) > 0, "incomplete pairs")
    wins = sum(c[k] and not b[k] for k in c)
    losses = sum(b[k] and not c[k] for k in b)
    n = wins + losses
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(min(wins, losses) + 1)) / (2**n))
    return wins, losses, len(b) - n, p


def audit():
    manifest = read(OUT / "manifest.json")
    require(manifest["data"] == digest(cases()) and manifest["wheel"] == SHA, "Data drift")
    with sqlite3.connect(f"file:{OUT}/campaign.sqlite?mode=ro", uri=True) as db:
        records = db.execute(
            "select request_id,state,reserved_usd,actual_usd,receipt_json from campaign_entries"
        ).fetchall()
        require(db.execute("pragma integrity_check").fetchone() == ("ok",), "Ledger integrity")
    ids = set()
    prices = {}
    models = Counter()
    for key, state, bound, charge, raw in records:
        require(state == "committed" and charge <= bound, key)
        row = read(OUT / "receipts" / (key + ".json"))
        r = row["receipt"]
        req = r["request"]
        m = req["model"]
        require(req["request_id"] == key and m in MODELS and r["response_id"] not in ids, key)
        require(
            experiment.json.loads(raw) == r
            and PRICES[m].pricing_revision == req["pricing_revision"],
            key,
        )
        ids.add(r["response_id"])
        u = r["usage"]
        cost = (
            (
                Decimal(u["input_tokens"])
                - Decimal(".95") * u["cached_input_tokens"]
                + 5 * u["output_tokens"]
            )
            * (1 if m == TERRA else 2)
            / 1000000
        )
        require(abs(cost - Decimal(str(charge))) < Decimal("1e-10"), key)
        prices[key] = cost
        models[m] += cost
    require(sum(prices.values()) <= Decimal(str(CAP)), "Exceeded cap")
    # Rebuild the entire schedule. Refuse missing evidence before entering ask().
    requested = set()
    original = experiment.ask

    def replay(db, key, *args, **kwargs):
        require(
            key in prices
            and (OUT / "receipts" / (key + ".json")).is_file()
            and key not in requested,
            key,
        )
        requested.add(key)
        return original(db, key, *args, **kwargs)

    def same(path, value):
        require(path.is_file() and read(path) == value, str(path))

    with (
        patch.object(experiment, "ask", replay),
        patch.object(experiment, "save", same),
        patch.object(experiment, "send_once", side_effect=RuntimeError("Offline only")),
    ):
        experiment.run()
    require(requested == set(prices), "Unexpected charges")
    return prices, models


def report():
    prices, models = audit()
    lock = read(OUT / "lock.json")
    challenger = lock["challenger"]
    rows = read(OUT / "test.json")
    by_model = {}
    lines = [
        "# BFCL v4 · HEL pilot",
        "",
        "Custom English single-turn sample, bfcl-eval 2026.3.23. Native Responses calls, "
        "no tool execution. Official Python AST checker for relevant tasks. "
        "Irrelevance requires a completed answer with zero calls. Not a leaderboard score.",
        "",
        f"{len(prices)} receipts, USD {sum(prices.values()):f} of {CAP}. "
        "Based on usage at pinned rates before credits or tax.",
        "",
        f"DEV winner {lock['dev_winner']}. Frozen challenger {challenger}.",
        "",
        "| Stage | Arm | Correct | Cost USD |",
        "|---|---|---:|---:|",
    ]
    for phase in ("G0", "G1", "G2"):
        dev = read(OUT / (phase + ".json"))
        for arm in sorted({r["arm"] for r in dev}):
            armrows = [r for r in dev if r["arm"] == arm]
            cost = sum(prices[r["key"]] for r in armrows) + prices.get("proposal-" + arm, 0)
            lines.append(
                f"| {phase} | {arm} | {sum(r['ok'] for r in armrows)}/{len(armrows)} | {cost:f} |"
            )
    lines += [
        "",
        "Costs include Sol proposals. Terra graded on DEV through the Python checker.",
        "",
        "| Category | Terra B | Terra HEL | Sol B | Sol HEL |",
        "|---|---:|---:|---:|---:|",
    ]
    for cat in (*CATEGORIES, "all"):
        scores = []
        for m in (TERRA, SOL):
            for a in ("B", challenger):
                subset = [
                    r
                    for r in rows
                    if r["model"] == m and r["arm"] == a and (cat == "all" or r["category"] == cat)
                ]
                require(len(subset) == (100 if cat == "all" else 25), "Missing task")
                scores.append(f"{sum(r['ok'] for r in subset)}/{len(subset)}")
                if cat == "all":
                    by_model[m, a] = {r["case"]: r["ok"] for r in subset}
        lines.append("| " + cat + " | " + " | ".join(scores) + " |")
    lines += ["", "## Paired results", ""]
    for m in (TERRA, SOL):
        b, c = by_model[m, "B"], by_model[m, challenger]
        w, losses, t, p = paired(b, c)
        lines.append(
            f"* {m} · {w} gains, {losses} regressions, {t} ties. Exact paired two-sided p={p:.4f}. "
            f"Whole campaign USD {models[m]:f}."
        )
        for a in ("B", challenger):
            subset = [r for r in rows if r["model"] == m and r["arm"] == a]
            cost = sum(prices[r["key"]] for r in subset)
            errors = Counter(r["error"] for r in subset if not r["ok"])
            lines.append(f"  * {a} test USD {cost:f}. Failures {dict(errors)}")
    lines += ["", "## Instructions", ""]
    for arm, prompt in lock["policies"].items():
        lines.append(
            "### " + arm + "\n\n" + "\n".join("    " + s for s in prompt.splitlines()) + "\n"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    result = report()
    (OUT / "report.md").write_text(result)
    print(result)
