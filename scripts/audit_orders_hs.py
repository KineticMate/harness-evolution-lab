#!/usr/bin/env python3
"""Read-only receipt reconciliation for the orders-domain model comparison.

The report contains aggregate token usage and cost only. It never exports
prompts, model output, cassette arguments, or credentials.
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

from hel.studies.generation_check import Totals, _difference, _usage  # noqa: E402

PREVIOUS_USD = 9.3648677
BUDGET_USD = 0.63
STAGES = {
    "oh_h_base": "claude-haiku-5-5",
    "oh_s_base": "claude-sonnet-5-5",
    "oh_h_alt": "claude-haiku-5-5",
    "oh_s_alt": "claude-sonnet-5-5",
}
REQUIRED_STAGES = {"oh_h_base", "oh_s_base"}
RATES = {
    "claude-haiku-5-5": (0.1, 0.5),
    "claude-sonnet-5-5": (2.0, 10.0),
}
REQUIRED_COLUMNS = {"stage", "model", "cost", "input", "output", "request_id", "status"}


def _receipts(database: Path, anomalies: list[str]) -> dict[tuple[str, str], Totals]:
    """Load complete receipts through a read-only database connection."""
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
    request_ids: set[str] = set()
    for stage, model, cost, inputs, outputs, request_id, status in rows:
        if not isinstance(stage, str) or not isinstance(model, str):
            anomalies.append("receipt has non-text stage or model")
            continue
        if not isinstance(request_id, str) or not request_id or request_id in request_ids:
            anomalies.append(f"{stage}: missing or duplicate request ID")
        if isinstance(request_id, str):
            request_ids.add(request_id)
        if status != "ok" or not isinstance(cost, int | float):
            anomalies.append(f"{stage}: incomplete receipt")
            continue
        if not isinstance(inputs, int) or not isinstance(outputs, int):
            anomalies.append(f"{stage}: incomplete token usage")
            continue
        expected_model = STAGES.get(stage)
        if expected_model and model != expected_model:
            anomalies.append(f"{stage}: wrong model {model}")
        rate = RATES.get(model)
        if expected_model and rate is None:
            anomalies.append(f"{stage}: unpriced model {model}")
        if rate:
            expected = (inputs * rate[0] + outputs * rate[1]) / 1_000_000
            if abs(float(cost) - expected) > 1e-9:
                anomalies.append(f"{stage}: {model} price mismatch")
        totals[stage, model].add(inputs, outputs, float(cost), status)
    return totals


def _cassettes(store: Path, expected_model: str) -> tuple[Totals, list[str]]:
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
            if not isinstance(args, dict) or args.get("model") != expected_model:
                anomalies.append(f"{path.parent.name}: unexpected cassette model")
                continue
            usage = _usage(entry)
            if usage is None:
                anomalies.append(f"{path.parent.name}: model cassette entry lacks complete usage")
                continue
            rate = RATES[expected_model]
            cost = (usage[0] * rate[0] + usage[1] * rate[1]) / 1_000_000
            total.add(*usage, cost, "ok")
    return total, anomalies


def audit(root: Path) -> dict[str, Any]:
    """Reconcile orders-domain receipts and cassettes without writing under root."""
    root = root.resolve()
    anomalies: list[str] = []
    receipt_rows = _receipts(root / "account.sqlite", anomalies)
    current_stages = set(STAGES)
    current_usd = sum(
        total.cost for (stage, _), total in receipt_rows.items() if stage in current_stages
    )
    previous_usd = sum(
        total.cost for (stage, _), total in receipt_rows.items() if stage not in current_stages
    )
    if abs(previous_usd - PREVIOUS_USD) > 1e-9:
        anomalies.append("previous pilot cost mismatch")
    if current_usd > BUDGET_USD + 1e-9 or previous_usd + current_usd > 10 + 1e-9:
        anomalies.append("orders comparison budget exceeded")
    rows = []
    for stage, model in STAGES.items():
        receipt = receipt_rows.get((stage, model), Totals())
        stage_exists = any(key_stage == stage for key_stage, _ in receipt_rows)
        optional_missing = stage not in REQUIRED_STAGES and not stage_exists
        if optional_missing and not (root / stage).exists():
            cassette, stage_anomalies = Totals(), []
        else:
            cassette, stage_anomalies = _cassettes(root / stage / "store", model)
        difference = _difference(receipt, cassette)
        if stage in REQUIRED_STAGES and not receipt.calls:
            stage_anomalies.append("missing comparison receipts")
        if stage_exists and (
            any(difference[key] != 0 for key in ("calls", "input_tokens", "output_tokens"))
            or abs(float(difference["cost"])) > 1e-9
        ):
            stage_anomalies.append("receipt/cassette mismatch")
        row = {
            "stage": stage,
            "model": model,
            "required": stage in REQUIRED_STAGES,
            "receipts": receipt.json(),
            "cassettes": cassette.json(),
            "difference": difference,
            "anomalies": stage_anomalies,
        }
        rows.append(row)
        anomalies.extend(f"{stage}: {issue}" for issue in stage_anomalies)
    return {
        "root": str(root),
        "read_only": True,
        "previous_usd": round(previous_usd, 7),
        "comparison_usd": round(current_usd, 7),
        "combined_usd": round(previous_usd + current_usd, 7),
        "remaining_usd": round(BUDGET_USD - current_usd, 7),
        "configurations": rows,
        "anomalies": anomalies,
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Orders Haiku and Sonnet comparison reconciliation",
        "",
        "Read-only accounting reconciliation. It excludes prompts, model output, "
        "cassette arguments and credentials.",
        "",
        f"Comparison cost ${report['comparison_usd']:.7f}. "
        f"Combined pilot cost ${report['combined_usd']:.7f}.",
        "",
        "| Configuration | Required | Model | Receipt calls | Cassette calls | "
        "Cost delta | Anomalies |",
        "|---|---|---|---:|---:|---:|---|",
    ]
    for row in report["configurations"]:
        lines.append(
            f"| {row['stage']} | {'yes' if row['required'] else 'no'} | {row['model']} | "
            f"{row['receipts']['calls']} | {row['cassettes']['calls']} | "
            f"{row['difference']['cost']:.9f} | {'; '.join(row['anomalies']) or '-'} |"
        )
    lines += ["", "## Anomalies", ""]
    lines.extend(f"- {item}" for item in report["anomalies"] or ["None"])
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
