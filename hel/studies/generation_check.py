"""Read-only receipt and cassette reconciliation for a three-generation pilot."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

GENERATIONS = ("gen1", "gen2", "gen3")
HAIKU = "claude-haiku-5-5"
OPUS = "claude-opus-5-5"
REQUIRED_COLUMNS = {"stage", "model", "bound", "cost", "input", "output", "request_id", "status"}


@dataclass
class Totals:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    statuses: Counter[str] = field(default_factory=Counter)

    def add(self, input_tokens: int, output_tokens: int, cost: float, status: str) -> None:
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cost += cost
        self.statuses[status] += 1

    def json(self) -> dict[str, Any]:
        data = asdict(self)
        data["statuses"] = dict(sorted(self.statuses.items()))
        return data


def _usage(entry: dict[str, Any]) -> tuple[int, int] | None:
    output = entry.get("output")
    if not isinstance(output, dict):
        return None
    nested = output.get("output")
    usage = nested.get("usage") if isinstance(nested, dict) else output.get("usage")
    if not isinstance(usage, dict):
        return None
    input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        return None
    return input_tokens, output_tokens


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def receipts(database: Path, anomalies: list[str]) -> dict[tuple[str, str], Totals]:
    if not database.is_file():
        raise ValueError(f"Receipt database is missing: {database}")
    with sqlite3.connect(f"file:{database.resolve()}?mode=ro", uri=True) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(calls)")}
        missing = REQUIRED_COLUMNS - columns
        if missing:
            raise ValueError(f"calls table lacks columns: {sorted(missing)}")
        rows = connection.execute(
            "SELECT stage, model, cost, input, output, status, request_id FROM calls"
        ).fetchall()
    result: dict[tuple[str, str], Totals] = defaultdict(Totals)
    seen: set[str] = set()
    for stage, model, cost, input_tokens, output_tokens, status, request_id in rows:
        if not request_id or request_id in seen:
            anomalies.append("missing or duplicate request ID")
        seen.add(request_id)
        if status != "ok" or cost is None or input_tokens is None or output_tokens is None:
            anomalies.append(f"{stage}: incomplete receipt")
        if model not in (HAIKU, OPUS):
            anomalies.append(f"{stage}: unexpected model")
        if not all(isinstance(value, str) for value in (stage, model, status)):
            continue
        if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
            continue
        result[stage, model].add(input_tokens, output_tokens, _number(cost), status)
    return result


def cassettes(store: Path) -> tuple[dict[str, Totals], list[str]]:
    """Return model-only cassette totals and safe anomaly descriptions."""
    result: dict[str, Totals] = defaultdict(Totals)
    anomalies: list[str] = []
    runs = store / "runs"
    if not runs.is_dir():
        return result, ["missing store/runs"]
    for path in sorted(runs.glob("*/cassette.jsonl")):
        run_id = path.parent.name
        for line_number, line in enumerate(path.read_text().splitlines(), 1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                anomalies.append(f"{run_id}: malformed cassette line {line_number}")
                continue
            if not isinstance(entry, dict) or entry.get("tool") != "model":
                continue
            args = entry.get("args")
            model = args.get("model") if isinstance(args, dict) else None
            if not isinstance(model, str):
                anomalies.append(f"{run_id}: model cassette entry lacks model name")
                model = "unknown"
            usage = _usage(entry)
            if usage is None:
                anomalies.append(f"{run_id}: model cassette entry lacks complete usage")
                continue
            result[model].add(usage[0], usage[1], _number(entry.get("cost_units")), "ok")
    return result, anomalies


def _difference(receipt: Totals, cassette: Totals) -> dict[str, float | int]:
    return {
        "calls": cassette.calls - receipt.calls,
        "input_tokens": cassette.input_tokens - receipt.input_tokens,
        "output_tokens": cassette.output_tokens - receipt.output_tokens,
        "cost": cassette.cost - receipt.cost,
    }


def _reconciliation_anomalies(difference: dict[str, float | int]) -> list[str]:
    issues = [key for key in ("calls", "input_tokens", "output_tokens") if difference[key] != 0]
    if abs(float(difference["cost"])) > 1e-9:
        issues.append("cost")
    return ["Haiku receipt/cassette mismatch: " + ", ".join(issues)] if issues else []


def check(root: Path) -> dict[str, Any]:
    """Reconcile only generation receipts and stores. It never writes under ``root``."""
    root = root.resolve()
    generations: list[dict[str, Any]] = []
    all_anomalies: list[str] = []
    receipt_rows = receipts(root / "account.sqlite", all_anomalies)
    prior_stages = {"search", "evolution", "orders"}
    prior = sum(t.cost for (stage, _), t in receipt_rows.items() if stage in prior_stages)
    incremental = sum(t.cost for (stage, _), t in receipt_rows.items() if stage not in prior_stages)
    if abs(prior - 2.7955927) > 1e-9:
        all_anomalies.append("prior pilot cost mismatch")
    if incremental > 7.20 + 1e-9 or incremental + prior > 10 + 1e-9:
        all_anomalies.append("pilot budget exceeded")
    for (stage, model), totals in receipt_rows.items():
        rate = 4.0 if model == OPUS else 0.1
        expected = rate * (totals.input_tokens + 5 * totals.output_tokens) / 1e6
        if abs(expected - totals.cost) > 1e-9:
            all_anomalies.append(f"{stage}: {model} price mismatch")
    unexpected_stages = sorted(
        {stage for stage, _ in receipt_rows} - prior_stages - set(GENERATIONS)
    )
    if unexpected_stages:
        all_anomalies.append("unexpected receipt stages: " + ", ".join(unexpected_stages))
    for stage in GENERATIONS:
        cassette_rows, anomalies = cassettes(root / stage / "store")
        haiku_receipt = receipt_rows.get((stage, HAIKU), Totals())
        haiku_cassette = cassette_rows.pop(HAIKU, Totals())
        opus_receipt = receipt_rows.get((stage, OPUS), Totals())
        if opus_receipt.calls != 1 or not haiku_receipt.calls:
            anomalies.append("expected one Opus proposal batch and Haiku evaluations")
        difference = _difference(haiku_receipt, haiku_cassette)
        anomalies.extend(_reconciliation_anomalies(difference))
        for model, totals in sorted(cassette_rows.items()):
            anomalies.append(f"unexpected model cassette entries: {model} ({totals.calls})")
        generations.append(
            {
                "stage": stage,
                "store": str(root / stage / "store"),
                "haiku_receipts": haiku_receipt.json(),
                "haiku_cassettes": haiku_cassette.json(),
                "haiku_difference": difference,
                "opus_receipts": opus_receipt.json(),
                "anomalies": anomalies,
            }
        )
        all_anomalies.extend(f"{stage}: {item}" for item in anomalies)
    return {
        "root": str(root),
        "read_only": True,
        "prior_usd": round(prior, 7),
        "incremental_usd": round(incremental, 7),
        "combined_usd": round(prior + incremental, 7),
        "generations": generations,
        "anomalies": all_anomalies,
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Generation pilot receipt reconciliation",
        "",
        "This is a read-only reconciliation of `account.sqlite` receipts and model cassette "
        "entries. "
        "It does not include prompts, tool arguments, model output or credentials.",
        "",
        f"Generations cost ${report['incremental_usd']:.7f} at list prices. "
        f"With the earlier ${report['prior_usd']:.7f}, the total is ${report['combined_usd']:.7f}.",
        "",
        "| Generation | Haiku receipt calls | Cassette calls | Input delta | Output delta | "
        "Cost delta | Opus receipts | Anomalies |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in report["generations"]:
        receipt, cassette, difference, opus = (
            row["haiku_receipts"],
            row["haiku_cassettes"],
            row["haiku_difference"],
            row["opus_receipts"],
        )
        lines.append(
            f"| {row['stage']} | {receipt['calls']} | {cassette['calls']} | "
            f"{difference['input_tokens']} | {difference['output_tokens']} | "
            f"{difference['cost']:.9f} | {opus['calls']} | "
            f"{'; '.join(row['anomalies']) or '-'} |"
        )
    lines += ["", "## Anomalies", ""]
    lines.extend(f"- {item}" for item in report["anomalies"]) if report[
        "anomalies"
    ] else lines.append("- None")
    return "\n".join(lines) + "\n"
