"""Read-only aggregation of pilot run records and cassettes."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Usage:
    runs: int = 0
    failed_runs: int = 0
    run_cost_units: float = 0.0
    cassette_cost_units: float = 0.0
    model_cost_units: float = 0.0
    model_calls: int = 0
    model_calls_with_usage: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    missing_cassettes: int = 0
    malformed_cassette_lines: int = 0
    cost_mismatch_runs: int = 0
    statuses: Counter[str] = field(default_factory=Counter)

    def add_run(self, record: dict[str, Any], cassette: Path) -> None:
        self.runs += 1
        status = record.get("status")
        self.statuses[str(status)] += 1
        if status != "ok":
            self.failed_runs += 1
        run_cost = _number(record.get("cost_units"))
        self.run_cost_units += run_cost
        if not cassette.is_file():
            self.missing_cassettes += 1
            if run_cost:
                self.cost_mismatch_runs += 1
            return
        cassette_cost = 0.0
        for line in cassette.read_text().splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                self.malformed_cassette_lines += 1
                continue
            if not isinstance(entry, dict):
                self.malformed_cassette_lines += 1
                continue
            cost = _number(entry.get("cost_units"))
            cassette_cost += cost
            if entry.get("tool") != "model":
                continue
            self.model_calls += 1
            self.model_cost_units += cost
            usage = _usage(entry)
            if usage is None:
                continue
            self.model_calls_with_usage += 1
            self.input_tokens += usage[0]
            self.output_tokens += usage[1]
        self.cassette_cost_units += cassette_cost
        # ``execute`` stores each run cost rounded to six decimal places, while a
        # cassette keeps individual tool costs. Keep aggregate totals untouched,
        # but compare the per-run values at the storage precision.
        if run_cost != round(cassette_cost, 6):
            self.cost_mismatch_runs += 1

    def row(self, harness_sha: str, dataset: str, fixture_sha: str) -> dict[str, Any]:
        data = asdict(self)
        data["statuses"] = dict(sorted(self.statuses.items()))
        data.update(
            harness_sha=harness_sha,
            dataset=dataset,
            fixture_sha=fixture_sha,
            run_cost_units=self.run_cost_units,
            cassette_cost_units=self.cassette_cost_units,
            model_cost_units=self.model_cost_units,
            cost_delta_units=self.run_cost_units - self.cassette_cost_units,
        )
        return data


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def _usage(entry: dict[str, Any]) -> tuple[int, int] | None:
    """Extract recorded model usage without trusting one adapter-specific shape."""
    output = entry.get("output")
    if not isinstance(output, dict):
        return None
    candidate = output.get("usage")
    if not isinstance(candidate, dict):
        nested = output.get("output")
        candidate = nested.get("usage") if isinstance(nested, dict) else None
    if not isinstance(candidate, dict):
        return None
    input_tokens = candidate.get("input_tokens")
    output_tokens = candidate.get("output_tokens")
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        return None
    return input_tokens, output_tokens


def dataset_index(root: Path) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Map task IDs and fixture signatures to declared public dataset IDs."""
    tasks: dict[str, set[str]] = defaultdict(set)
    fixtures: dict[str, set[str]] = defaultdict(set)
    if not root.is_dir():
        return tasks, fixtures
    for manifest_path in root.rglob("MANIFEST.json"):
        try:
            manifest = json.loads(manifest_path.read_text())
            dataset_id = manifest["id"]
        except (OSError, KeyError, TypeError, json.JSONDecodeError):
            continue
        if not isinstance(dataset_id, str):
            continue
        checksums = manifest.get("checksums")
        catalog = checksums.get("catalog.json") if isinstance(checksums, dict) else None
        if isinstance(catalog, str):
            fixtures[catalog].add(dataset_id)
        # Sealed data must never be discovered merely because a caller supplied a
        # broad datasets root. These two public names are the complete allowlist.
        for path in (manifest_path.parent / "dev.jsonl", manifest_path.parent / "selection.jsonl"):
            if not path.is_file():
                continue
            for line in path.read_text().splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                task_id = row.get("id") if isinstance(row, dict) else None
                if isinstance(task_id, str):
                    tasks[task_id].add(dataset_id)
    return tasks, fixtures


def _dataset_for_run(
    task_id: str, fixture_sha: str, tasks: dict[str, set[str]], fixtures: dict[str, set[str]]
) -> str:
    # Search adapters use the catalog hash exactly. Orders adapters concatenate its
    # first 32 characters with a domain-contract hash, hence the prefix comparison.
    fixture_matches = {
        dataset
        for catalog, datasets in fixtures.items()
        if fixture_sha == catalog or fixture_sha.startswith(catalog[:32])
        for dataset in datasets
    }
    if len(fixture_matches) == 1:
        return next(iter(fixture_matches))
    task_matches = tasks.get(task_id, set())
    return (
        next(iter(task_matches))
        if len(task_matches) == 1
        else "unknown"
        if not task_matches
        else "ambiguous"
    )


def summarize(store: Path, datasets: Path) -> dict[str, Any]:
    """Aggregate a store without executing a run, reading credentials or using a network."""
    runs = store.resolve() / "runs"
    if not runs.is_dir():
        raise ValueError(f"Not an artifact store with runs/: {store}")
    task_index, fixture_index = dataset_index(datasets.resolve())
    groups: dict[tuple[str, str, str], Usage] = {}
    malformed_runs = 0
    for run_path in sorted(runs.glob("*/run.json")):
        try:
            record = json.loads(run_path.read_text())
            harness = record["harness_sha"]
            fixture = record["fixture_sha"]
            task_id = record["task_id"]
        except (OSError, KeyError, TypeError, json.JSONDecodeError):
            malformed_runs += 1
            continue
        if not all(isinstance(value, str) for value in (harness, fixture, task_id)):
            malformed_runs += 1
            continue
        dataset = _dataset_for_run(task_id, fixture, task_index, fixture_index)
        key = harness, dataset, fixture
        groups.setdefault(key, Usage()).add_run(record, run_path.with_name("cassette.jsonl"))
    rows = [usage.row(*key) for key, usage in sorted(groups.items())]
    return {
        "store": str(store.resolve()),
        "datasets_root": str(datasets.resolve()),
        "read_only": True,
        "run_groups": rows,
        "malformed_run_records": malformed_runs,
        "totals": {
            "runs": sum(row["runs"] for row in rows),
            "failed_runs": sum(row["failed_runs"] for row in rows),
            "model_calls": sum(row["model_calls"] for row in rows),
            "model_calls_with_usage": sum(row["model_calls_with_usage"] for row in rows),
            "input_tokens": sum(row["input_tokens"] for row in rows),
            "output_tokens": sum(row["output_tokens"] for row in rows),
            "run_cost_units": round(sum(row["run_cost_units"] for row in rows), 9),
            "cassette_cost_units": round(sum(row["cassette_cost_units"] for row in rows), 9),
            "model_cost_units": round(sum(row["model_cost_units"] for row in rows), 9),
            "missing_cassettes": sum(row["missing_cassettes"] for row in rows),
            "cost_mismatch_runs": sum(row["cost_mismatch_runs"] for row in rows),
        },
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Claude pilot raw usage summary",
        "",
        "Read-only aggregation of `run.json` and `cassette.jsonl`. It contains no prompts, "
        "tool arguments, model outputs or credentials.",
        "",
        "| Harness | Dataset | Fixture | Runs | Failed | Model calls | Usage calls | "
        "Input tokens | Output tokens | Model cost units | Run/cassette delta |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["run_groups"]:
        lines.append(
            f"| `{row['harness_sha'][:12]}` | {row['dataset']} | `{row['fixture_sha'][:12]}` | "
            f"{row['runs']} | {row['failed_runs']} | {row['model_calls']} | "
            f"{row['model_calls_with_usage']} | {row['input_tokens']} | {row['output_tokens']} | "
            f"{row['model_cost_units']:.9f} | {row['cost_delta_units']:.9f} |"
        )
    totals = report["totals"]
    lines += [
        "",
        "## Integrity",
        "",
        f"Malformed run records: {report['malformed_run_records']}. Missing cassettes: "
        f"{totals['missing_cassettes']}. Run/cassette cost mismatches: "
        f"{totals['cost_mismatch_runs']}.",
        "",
        "`cost_units` are recorded execution cost units. They are only API-price estimates when "
        "the producing adapter defines them that way. Token counts are included only when a model "
        "cassette entry recorded both input and output usage.",
        "",
    ]
    return "\n".join(lines)
