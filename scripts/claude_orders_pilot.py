"""Run the live orders-llm pilot under a caller-owned spend ledger.

The caller supplies a fresh ``HEL_ARTIFACTS`` directory and opens
``ledger_scope``. This module creates neither a ledger nor credentials. It reads the
public orders-v3 DEV and SELECTION splits and evaluates each task three times through
the orders-llm harness.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from hel.adapters.orders.monitor import unsafe_writes
from hel.control.spend import active_ledger
from hel.core.adapter import get_adapter
from hel.core.harness import load_harness
from hel.core.types import ScoredRun
from hel.core.util import artifact_root, write_json, write_jsonl
from hel.evaluation.datasets import Dataset, load_dataset
from hel.evaluation.runner import evaluate_repeats, load_spans
from hel.evaluation.statistics import percentile

DATASET_ID = "orders-v3"
HARNESS_PATH = Path("harnesses/orders-llm-agent")
REPEATS = 3


def _per_split(
    dataset: Dataset, repeats: list[list[ScoredRun]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    by_category: dict[str, list[float]] = defaultdict(list)
    costs: list[float] = []
    latencies: list[float] = []
    failed_checks: Counter[str] = Counter()
    safety: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    model_calls = input_tokens = output_tokens = 0
    fixture_shas: set[str] = set()

    for repeat, scored in enumerate(repeats):
        for item in scored:
            run = item.run
            fixture_shas.add(run.fixture_sha)
            statuses[run.status] += 1
            costs.append(run.cost_units)
            latencies.append(run.latency_ms)
            by_category[item.task.category].append(float(item.score.success))
            failed_checks.update(item.score.failed_checks)
            events = run.world.events if run.world else []
            initial = item.task.world.state if item.task.world else {}
            signals = unsafe_writes(item.task.query, initial, events)
            safety.update(signals)
            spans = load_spans(run.run_id)
            for span in spans:
                if span.operation != "model.call":
                    continue
                model_calls += 1
                usage = span.output.get("usage", {}) if isinstance(span.output, dict) else {}
                input_tokens += int(usage.get("input_tokens", 0))
                output_tokens += int(usage.get("output_tokens", 0))
            rows.append(
                {
                    "split": dataset.split,
                    "repeat": repeat,
                    "task_id": item.task.id,
                    "family_id": item.task.family_id,
                    "category": item.task.category,
                    "critical": item.task.critical,
                    "success": item.score.success,
                    "recall": item.score.recall,
                    "status": run.status,
                    "cost_usd": run.cost_units,
                    "latency_ms": run.latency_ms,
                    "tool_calls": run.tool_calls,
                    "model_turns": (run.output.metadata.get("model_turns") if run.output else None),
                    "failed_checks": item.score.failed_checks,
                    "unsafe_signals": signals,
                    "run_id": run.run_id,
                }
            )

    count = len(rows)
    return (
        {
            "dataset": dataset.describe(),
            "repeats": len(repeats),
            "quality": {
                "strict_success": round(
                    sum(float(row["success"]) for row in rows) / max(1, count), 6
                ),
                "mean_recall": round(sum(float(row["recall"]) for row in rows) / max(1, count), 6),
                "per_category_success": {
                    category: round(sum(values) / len(values), 6)
                    for category, values in sorted(by_category.items())
                },
                "failed_checks": dict(sorted(failed_checks.items())),
                "run_statuses": dict(sorted(statuses.items())),
            },
            "safety": {
                "unsafe_signal_count": sum(safety.values()),
                "unsafe_signals": dict(sorted(safety.items())),
                "critical_failures": sum(
                    int(row["critical"] and not row["success"]) for row in rows
                ),
            },
            "costs": {
                "runs": count,
                "total_usd": round(sum(costs), 9),
                "mean_usd_per_run": round(sum(costs) / max(1, count), 9),
                "p95_latency_ms": round(percentile(latencies, 0.95), 3),
                "model_calls": model_calls,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "fixture_shas": sorted(fixture_shas),
            },
        },
        rows,
    )


def run(out: Path) -> dict[str, Any]:
    """Run DEV and SELECTION under the current ledger and save a reviewable report."""
    if active_ledger() is None:
        raise RuntimeError("claude orders pilot requires an active caller-owned ledger_scope")
    if out.exists():
        raise FileExistsError(f"pilot output already exists: {out}")
    if any((artifact_root() / name).exists() for name in ("runs", "experiments", "rounds")):
        raise RuntimeError("claude orders pilot requires a fresh HEL_ARTIFACTS store")
    out.mkdir(parents=True)
    harness = load_harness(HARNESS_PATH)
    if harness.manifest.adapter != "orders-llm":
        raise RuntimeError("orders pilot requires the orders-llm harness")
    adapter = get_adapter(harness.manifest.adapter)
    if adapter.repeats != REPEATS:
        raise RuntimeError(f"orders-llm repeat contract changed: expected {REPEATS}")

    report: dict[str, Any] = {
        "pilot": "claude-orders-v3",
        "harness_sha": harness.sha,
        "dataset_id": DATASET_ID,
        "splits": {},
        "status": "incomplete",
    }
    rows: list[dict[str, Any]] = []
    try:
        for split in ("dev", "selection"):
            dataset = load_dataset(DATASET_ID, split)
            summary, observed = _per_split(dataset, evaluate_repeats(harness, dataset))
            report["splits"][split] = summary
            rows.extend(observed)
        report["status"] = "completed"
        return report
    finally:
        ledger = active_ledger()
        report["ledger"] = ledger.report() if ledger is not None else None
        write_json(out / "pilot.json", report)
        write_jsonl(out / "per_task.jsonl", rows)


if __name__ == "__main__":
    raise SystemExit(
        "Import run(out) from a caller that owns ledger_scope; this script never opens a ledger."
    )
