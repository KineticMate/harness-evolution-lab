#!/usr/bin/env python3
"""Read-only reconciliation for the G4--G6 Claude pilot.

The report contains aggregate usage and costs. No prompts, outputs, or keys are exported.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hel.studies.generation_check import (  # noqa: E402
    HAIKU,
    OPUS,
    Totals,
    _difference,
    _usage,
)

PREVIOUS_USD = 5.7608298
BUDGET_USD = 10 - PREVIOUS_USD
STAGES = ("gen4", "gen5", "gen6")
OPTIONAL_STAGE = "verify"
RATES = {HAIKU: (0.1, 0.5), OPUS: (4.0, 20.0)}
REQUIRED_COLUMNS = {"stage", "model", "cost", "input", "output", "request_id", "status"}


def _totals(database: Path, anomalies: list[str]) -> dict[tuple[str, str], Totals]:
    """Load complete receipts through a read-only SQLite connection."""
    if not database.is_file():
        raise ValueError(f"Receipt database is missing: {database}")
    with sqlite3.connect(f"file:{database.resolve()}?mode=ro", uri=True) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(calls)")}
        missing = REQUIRED_COLUMNS - columns
        if missing:
            raise ValueError(f"calls table lacks columns: {sorted(missing)}")
        rows = db.execute(
            "SELECT stage, model, cost, input, output, request_id, status FROM calls"
        ).fetchall()
    totals: dict[tuple[str, str], Totals] = defaultdict(Totals)
    seen: set[str] = set()
    for stage, model, cost, input_tokens, output_tokens, request_id, status in rows:
        if not isinstance(stage, str) or not isinstance(model, str):
            anomalies.append("receipt has non-text stage or model")
            continue
        if not isinstance(request_id, str) or not request_id or request_id in seen:
            anomalies.append(f"{stage}: missing or duplicate request ID")
        if isinstance(request_id, str):
            seen.add(request_id)
        if status != "ok" or not isinstance(cost, int | float):
            anomalies.append(f"{stage}: incomplete receipt")
            continue
        if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
            anomalies.append(f"{stage}: incomplete token usage")
            continue
        if model not in RATES:
            anomalies.append(f"{stage}: unexpected model {model}")
            continue
        expected = (input_tokens * RATES[model][0] + output_tokens * RATES[model][1]) / 1e6
        if abs(float(cost) - expected) > 1e-9:
            anomalies.append(f"{stage}: {model} price mismatch")
        totals[stage, model].add(input_tokens, output_tokens, float(cost), status)
    return totals


def _cassettes(store: Path) -> tuple[Totals, list[str]]:
    total, anomalies = Totals(), []
    runs = store / "runs"
    if not runs.is_dir():
        return total, ["missing store/runs"]
    for path in sorted(runs.glob("*/cassette.jsonl")):
        for line_number, line in enumerate(path.read_text().splitlines(), 1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                anomalies.append(f"{path.parent.name}: malformed cassette line {line_number}")
                continue
            if not isinstance(entry, dict) or entry.get("tool") != "model":
                continue
            args = entry.get("args")
            if not isinstance(args, dict) or args.get("model") != HAIKU:
                anomalies.append(f"{path.parent.name}: unexpected cassette model")
                continue
            usage = _usage(entry)
            if usage is None:
                anomalies.append(f"{path.parent.name}: model cassette entry lacks complete usage")
                continue
            cost = (usage[0] * RATES[HAIKU][0] + usage[1] * RATES[HAIKU][1]) / 1e6
            total.add(*usage, cost, "ok")
    return total, anomalies


def audit(root: Path) -> dict[str, Any]:
    """Return a self-contained G4--G6 receipt and cassette reconciliation."""
    root = root.resolve()
    anomalies: list[str] = []
    receipt_rows = _totals(root / "account.sqlite", anomalies)
    stages_present = {stage for stage, _ in receipt_rows}
    current_stages = set(STAGES) | {OPTIONAL_STAGE}
    current_usd = sum(
        total.cost for (stage, _), total in receipt_rows.items() if stage in current_stages
    )
    previous_usd = sum(
        total.cost for (stage, _), total in receipt_rows.items() if stage not in current_stages
    )
    if abs(previous_usd - PREVIOUS_USD) > 1e-9:
        anomalies.append("previous pilot cost mismatch")
    if current_usd > BUDGET_USD + 1e-9 or previous_usd + current_usd > 10 + 1e-9:
        anomalies.append("G4--G6 budget exceeded")
    earlier_stages = {"search", "evolution", "orders", "gen1", "gen2", "gen3"}
    unexpected = sorted(stages_present - current_stages - earlier_stages)
    if unexpected:
        anomalies.append("unexpected receipt stages: " + ", ".join(unexpected))
    stages: list[dict[str, Any]] = []
    for stage in (*STAGES, OPTIONAL_STAGE):
        cassette, stage_anomalies = _cassettes(root / stage / "store")
        haiku = receipt_rows.get((stage, HAIKU), Totals())
        opus = receipt_rows.get((stage, OPUS), Totals())
        if stage in STAGES and (haiku.calls == 0 or opus.calls != 1):
            stage_anomalies.append("expected Haiku evaluations and one Opus proposal batch")
        if stage == OPTIONAL_STAGE and stage not in stages_present and not (root / stage).exists():
            stage_anomalies = []
        difference = _difference(haiku, cassette)
        if (
            any(difference[key] != 0 for key in ("calls", "input_tokens", "output_tokens"))
            or abs(float(difference["cost"])) > 1e-9
        ):
            stage_anomalies.append("Haiku receipt/cassette mismatch")
        stages.append(
            {
                "stage": stage,
                "haiku_receipts": haiku.json(),
                "haiku_cassettes": cassette.json(),
                "haiku_difference": difference,
                "opus_receipts": opus.json(),
                "anomalies": stage_anomalies,
            }
        )
        anomalies.extend(f"{stage}: {issue}" for issue in stage_anomalies)
    return {
        "root": str(root),
        "read_only": True,
        "previous_usd": round(previous_usd, 7),
        "g456_usd": round(current_usd, 7),
        "combined_usd": round(previous_usd + current_usd, 7),
        "remaining_usd": round(BUDGET_USD - current_usd, 7),
        "stages": stages,
        "anomalies": anomalies,
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# G4--G6 receipt reconciliation",
        "",
        "Read-only accounting reconciliation. It excludes prompts, model outputs, "
        "cassette arguments, and credentials.",
        "",
        f"G4--G6 cost ${report['g456_usd']:.7f}. "
        f"Combined pilot cost ${report['combined_usd']:.7f}.",
        "",
        "| Stage | Haiku receipts | Cassette calls | Opus receipts | Cost delta | Anomalies |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for row in report["stages"]:
        lines.append(
            f"| {row['stage']} | {row['haiku_receipts']['calls']} | "
            f"{row['haiku_cassettes']['calls']} | {row['opus_receipts']['calls']} | "
            f"{row['haiku_difference']['cost']:.9f} | {'; '.join(row['anomalies']) or '-'} |"
        )
    lines += ["", "## Anomalies", ""]
    if report["anomalies"]:
        lines.extend(f"- {item}" for item in report["anomalies"])
    else:
        lines.append("- None")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    args.out.with_suffix(".md").write_text(markdown(report))
    print(f"Report: {args.out}")
    print(f"Anomalies: {len(report['anomalies'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
