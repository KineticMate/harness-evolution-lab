"""Render paired reports as JSON, CSV and Markdown."""

from __future__ import annotations

import csv
from pathlib import Path

from hel.core.types import PairedReport
from hel.core.util import artifact_root, write_json


def aggregate_only(report: PairedReport) -> PairedReport:
    """Strip every task identifier before crossing the holdout boundary."""
    return report.model_copy(
        update={
            "per_task": [],
            "new_unsafe_task_ids": [],
            "task_regression_ids": [],
            "critical_regressions": ["<redacted>"] * len(report.critical_regressions),
        }
    )


def _interval(value: float | None, ci: tuple[float, float] | None, unit: str) -> str:
    if value is None:
        return "unavailable"
    limits = f"[{ci[0]:+.2f}, {ci[1]:+.2f}]" if ci else "unavailable"
    return f"{value:+.2f}{unit} (95% CI {limits})"


def hard_failures(report: PairedReport) -> str:
    """Failed runs of both sides, how many a service caused, and how many samples ran again."""

    def both(candidate: int | None, baseline: int | None) -> str:
        return f"{candidate} (baseline: {'not recorded' if baseline is None else baseline})"

    text = f"Hard failures: {both(report.hard_failures, report.baseline_hard_failures)}."
    if report.service_failures or report.baseline_service_failures:
        caused = both(report.service_failures, report.baseline_service_failures)
        text += f" Caused by a service: {caused}."
    if report.retries or report.baseline_retries:
        text += f" Repeated runs: {both(report.retries, report.baseline_retries)}."
    return text


def markdown(report: PairedReport, title: str = "Paired evaluation") -> str:
    d = report.dataset
    lines = [
        f"# {title}: `{report.experiment_id}`",
        "",
        f"- Baseline harness: `{report.baseline_sha[:12]}`",
        f"- Candidate harness: `{report.candidate_sha[:12]}`",
        f"- Dataset: `{d['id']}` split `{d['split']}` version `{d['version']}` "
        f"(sha256 `{d['checksum'][:12]}`)",
        f"- Tasks: {report.n_tasks} in {report.n_families} families, "
        f"{report.n_runs_per_task} run per task",
        "",
        "| Metric | Baseline | Candidate | Delta |",
        "|---|---:|---:|---:|",
        f"| Strict success | {report.success_baseline:.3f} | {report.success_candidate:.3f} "
        f"| {report.delta_pp:+.2f} pp |",
        f"| Recall@5 | {report.recall_baseline:.3f} | {report.recall_candidate:.3f} "
        f"| {report.recall_candidate - report.recall_baseline:+.3f} |",
        f"| MRR@5 | {report.mrr_baseline:.3f} | {report.mrr_candidate:.3f} "
        f"| {report.mrr_candidate - report.mrr_baseline:+.3f} |",
        f"| Mean cost (simulated) | 1.00x | {report.cost_multiplier:.2f}x | |",
        f"| p95 latency (simulated) | 1.00x | {report.p95_latency_multiplier:.2f}x | |",
        "",
        f"**95% CI of the success delta:** [{report.ci95_pp[0]:+.2f}, {report.ci95_pp[1]:+.2f}] pp "
        f"({report.ci_method}).",
        "",
        f"Wins / losses / ties: {report.wins} / {report.losses} / {report.ties}. "
        f"{hard_failures(report)} "
        f"Critical regressions: {len(report.critical_regressions)}.",
        "",
        "Positive changes below indicate improvement.",
        "",
        "- Mean cost saving " + _interval(report.cost_saving_pct, report.cost_saving_ci95_pct, "%"),
        "- p95 latency saving "
        + _interval(report.latency_saving_pct, report.latency_saving_ci95_pct, "%"),
        "- Unsafe run rate reduction "
        + _interval(report.safety_gain_pp, report.safety_gain_ci95_pp, " pp"),
        f"- Tasks with new unsafe signals {report.new_unsafe}",
        *[f"- {error}" for error in report.objective_measurement_errors],
        "",
        "| Category | n | Baseline | Candidate | Delta |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, cat in report.per_category.items():
        lines.append(
            f"| {name} | {cat.n} | {cat.success_baseline:.2f} | {cat.success_candidate:.2f} "
            f"| {cat.delta_pp:+.1f} pp |"
        )
    lines += stratum_table(report)
    if report.warnings:
        lines += ["", "**Caveats**", ""] + [f"- {w}" for w in report.warnings]
    return "\n".join(lines) + "\n"


def stratum_table(report: PairedReport) -> list[str]:
    """Markdown lines for the per-stratum results; empty for a dataset without strata."""
    if not report.per_stratum:
        return []
    lines = [
        "",
        "| Stratum | n | Families | Baseline | Candidate | Delta | 95% CI |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for name, s in report.per_stratum.items():
        lines.append(
            f"| {name} | {s.n} | {s.n_families} | {s.success_baseline:.3f} "
            f"| {s.success_candidate:.3f} | {s.delta_pp:+.2f} pp "
            f"| [{s.ci95_pp[0]:+.2f}, {s.ci95_pp[1]:+.2f}] pp |"
        )
    return lines


def save(report: PairedReport, directory: Path | None = None, *, per_task: bool = True) -> Path:
    directory = directory or artifact_root() / "experiments" / report.experiment_id
    directory.mkdir(parents=True, exist_ok=True)
    payload = report if per_task else aggregate_only(report)
    write_json(directory / "report.json", payload.model_dump())
    (directory / "report.md").write_text(markdown(payload))
    if per_task:
        with (directory / "per_task.csv").open("w", newline="") as handle:
            writer = csv.writer(handle)
            fields = list(report.per_task[0].model_dump()) if report.per_task else []
            writer.writerow(fields)
            for row in report.per_task:
                writer.writerow([row.model_dump()[f] for f in fields])
    return directory
