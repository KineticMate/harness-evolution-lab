"""Reconcile Claude token receipts with all local run cassettes for a finished pilot."""

from __future__ import annotations

import argparse
import sqlite3
from decimal import Decimal
from pathlib import Path

from hel.core.util import read_json, write_json
from hel.studies.pilot_summary import summarize


def reconcile(root: Path):
    plan = read_json(root / "plan.json")
    db = sqlite3.connect((root / "account.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    stats = []
    for stage, model, status, n, i, o, cost in db.execute(
        """select stage,model,status,count(*),sum(input),sum(output),total(cost)
           from calls group by stage,model,status order by stage,model,status"""
    ):
        if status != "ok":
            raise ValueError(f"{n} unverified calls: {stage} {status}")
        pin, pout = map(lambda x: Decimal(str(x)), plan["prices"][model])
        usd = (pin * i + pout * o) / 1_000_000
        if abs(cost - float(usd)) > 1e-8:
            raise ValueError("provider receipt ledger differs from token pricing")
        stats.append(
            dict(stage=stage, model=model, calls=n, input_tokens=i, output_tokens=o, usd=float(usd))
        )
    n, distinct = db.execute("select count(*),count(distinct request_id) from calls").fetchone()
    if not n or distinct != n:
        raise ValueError("missing or duplicate provider response IDs")
    checks = {}
    for bucket, stages in {
        "search": ["search"],
        "evolution": ["evolution"],
        "orders": ["orders", "probes"],
    }.items():
        for stage in stages:
            path = root / stage
            if not (path / "complete.json").is_file():
                raise ValueError(f"{stage} has not completed")
            report = summarize(path / "store", Path("datasets"))
            write_json(path / "usage.json", report)
            t = checks[stage] = report["totals"]
            if (
                report["malformed_run_records"]
                or t["missing_cassettes"]
                or t["cost_mismatch_runs"]
                or t["model_calls"] != t["model_calls_with_usage"]
            ):
                raise ValueError("missing or malformed usage evidence")
        runs = [s for s in stats if s["stage"] == bucket and s["model"] == "claude-haiku-5-5"]
        for metric, field in [
            ("model_calls", "calls"),
            ("input_tokens", "input_tokens"),
            ("output_tokens", "output_tokens"),
            ("model_cost_units", "usd"),
        ]:
            if abs(sum(checks[k][metric] for k in stages) - sum(r[field] for r in runs)) > 1e-8:
                raise ValueError(f"{bucket}: {metric} mismatch")
    total = round(sum(r["usd"] for r in stats), 9)
    return dict(
        call_groups=stats,
        unique_receipts=n,
        total_usd=total,
        unspent_usd=round(plan["cap"] - total, 9),
        runs=checks,
        note="Standard API prices applied to response usage. No invoice or credits included.",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    result = reconcile(args.root)
    write_json(args.root / "reconciled.json", result)
    print(result["unique_receipts"], result["total_usd"], result["unspent_usd"])
