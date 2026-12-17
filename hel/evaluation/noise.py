"""A/A calibration for stochastic agent evaluation.

An A/A trial evaluates one unchanged harness twice with disjoint repeat indices.
It measures false gate *constraint* rejections, not whether an unchanged harness is
eligible for promotion.  An unchanged harness is expected to fail the improvement
evidence gate.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from hel.control.policy import GatePolicy, SelectionGate
from hel.core.adapter import get_adapter
from hel.core.harness import Harness
from hel.core.types import PairedReport, ScoredRun, Task
from hel.core.util import canonical_json, sha256_text, short_id
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate_repeats, load_run
from hel.evaluation.scorers import score_run
from hel.evolution.selection import constraint_violations


@dataclass(frozen=True)
class NoiseTrial:
    """One independent A/A comparison and its gate result."""

    index: int
    delta_pp: float
    flip_rate: float
    constraint_reasons: list[str]


@dataclass(frozen=True)
class NoiseCalibration:
    """Aggregate A/A evidence, safe to persist as JSON through ``to_dict``."""

    harness_sha: str
    dataset: dict[str, object]
    repeats_per_side: int
    trials: list[NoiseTrial]

    @property
    def false_constraint_rejection_rate(self) -> float:
        return sum(bool(t.constraint_reasons) for t in self.trials) / max(1, len(self.trials))

    @property
    def mean_absolute_delta_pp(self) -> float:
        return sum(abs(t.delta_pp) for t in self.trials) / max(1, len(self.trials))

    @property
    def mean_flip_rate(self) -> float:
        return sum(t.flip_rate for t in self.trials) / max(1, len(self.trials))

    def to_dict(self) -> dict[str, object]:
        return {
            "harness_sha": self.harness_sha,
            "dataset": self.dataset,
            "repeats_per_side": self.repeats_per_side,
            "trials": [asdict(t) for t in self.trials],
            "false_constraint_rejection_rate": self.false_constraint_rejection_rate,
            "mean_absolute_delta_pp": self.mean_absolute_delta_pp,
            "mean_flip_rate": self.mean_flip_rate,
        }


def summarize_noise(
    harness: Harness,
    dataset: Dataset,
    reports: list[PairedReport],
    gate: SelectionGate,
    repeats_per_side: int,
) -> NoiseCalibration:
    """Summarize already-built paired reports.

    Keeping this function independent of execution lets tests and offline analysis
    use recorded A/A reports.
    """
    trials: list[NoiseTrial] = []
    for index, report in enumerate(reports):
        _validate_aa_report(report, harness, dataset, repeats_per_side)
        flips = report.wins + report.losses
        trials.append(
            NoiseTrial(
                index=index,
                delta_pp=report.delta_pp,
                flip_rate=flips / max(1, report.n_tasks),
                constraint_reasons=constraint_violations(report, gate),
            )
        )
    return NoiseCalibration(harness.sha, dataset.describe(), repeats_per_side, trials)


def _validate_aa_report(
    report: PairedReport,
    harness: Harness,
    dataset: Dataset,
    repeats_per_side: int,
) -> None:
    """Reject comparison evidence that cannot establish an A/A noise floor."""
    if report.baseline_sha != harness.sha or report.candidate_sha != harness.sha:
        raise ValueError("Noise calibration accepts only A/A reports for the requested harness")
    if (
        report.dataset.get("id") != dataset.dataset_id
        or report.dataset.get("checksum") != dataset.checksum
    ):
        raise ValueError("Noise calibration report belongs to a different dataset")
    if report.n_tasks != len(dataset.tasks) or report.n_runs_per_task != repeats_per_side:
        raise ValueError("Noise calibration report has a different task or repeat count")


def calibrate_sample_pool(
    harness: Harness,
    dataset: Dataset,
    samples: list[list[ScoredRun]],
    gate: GatePolicy,
    *,
    repeat_counts: tuple[int, ...] = (1, 3),
    deterministic: bool = False,
) -> dict[int, NoiseCalibration]:
    """Compare repeat counts using an archived or scripted pool of A/A samples.

    Every list in ``samples`` is one full task pass.  Each repeat count consumes
    adjacent groups of ``2 * repeat_count`` passes as A/A trials.  A pass is never
    reused within one calibration, making the comparison auditable without provider
    calls.  The caller owns loading archived runs and must keep task order intact.
    """
    if dataset.split not in ("dev", "selection"):
        raise ValueError("Noise calibration only accepts public splits")
    if not repeat_counts or any(count < 1 for count in repeat_counts):
        raise ValueError("Repeat counts must be positive")
    _validate_sample_pool(harness, dataset, samples)
    reports_by_count: dict[int, list[PairedReport]] = {count: [] for count in repeat_counts}
    for count in repeat_counts:
        width = 2 * count
        for start in range(0, len(samples) - width + 1, width):
            baseline = samples[start : start + count]
            candidate = samples[start + count : start + width]
            reports_by_count[count].append(
                build_report(baseline, candidate, dataset, deterministic=deterministic)
            )
        if not reports_by_count[count]:
            raise ValueError(f"Need at least {width} complete samples for {count} repeats")
    return {
        count: summarize_noise(harness, dataset, reports, gate.selection, count)
        for count, reports in reports_by_count.items()
    }


def _validate_sample_pool(
    harness: Harness, dataset: Dataset, samples: list[list[ScoredRun]]
) -> None:
    """Check that archived samples are full, aligned A/A inputs before aggregation."""
    if not samples:
        raise ValueError("Noise calibration needs complete samples")
    expected_ids = [task.id for task in dataset.tasks]
    adapter = get_adapter(harness.manifest.adapter)
    fixture_sha = adapter.fixture_sha(dataset.fixture_dir)
    seen_runs: set[str] = set()
    for sample in samples:
        if [item.task.id for item in sample] != expected_ids:
            raise ValueError(
                "Noise calibration samples must contain the complete ordered task list"
            )
        for item in sample:
            if item.run.harness_sha != harness.sha or item.run.fixture_sha != fixture_sha:
                raise ValueError("Noise calibration sample belongs to another harness or fixture")
            if item.run.run_id in seen_runs:
                raise ValueError("Noise calibration samples reuse a stochastic run ID")
            seen_runs.add(item.run.run_id)


def _expected_fresh_run_id(harness: Harness, dataset: Dataset, task: Task, repeat: int) -> str:
    """Mirror ``runner.execute`` without executing an agent or opening a provider."""
    adapter = get_adapter(harness.manifest.adapter)
    parts = [harness.sha, adapter.fixture_sha(dataset.fixture_dir), task.id, task.query, "fresh"]
    if task.world is not None:
        parts.append(sha256_text(canonical_json(task.world.model_dump())))
    return short_id("run", *parts, *([f"repeat{repeat}"] if repeat else []))


def load_archived_samples(
    harness: Harness, dataset: Dataset, repeats: list[int]
) -> list[list[ScoredRun]]:
    """Rebuild scored A/A samples from recorded fresh runs only.

    ``load_run`` resolves runs under ``HEL_ARTIFACTS``. Callers must point that
    environment variable at the artifact store before invoking this function.
    """
    if dataset.split not in ("dev", "selection"):
        raise ValueError("Noise calibration only accepts public splits")
    if not repeats or len(set(repeats)) != len(repeats) or any(repeat < 0 for repeat in repeats):
        raise ValueError("Repeat indices must be unique nonnegative integers")
    samples: list[list[ScoredRun]] = []
    for repeat in repeats:
        sample: list[ScoredRun] = []
        for task in dataset.tasks:
            expected_id = _expected_fresh_run_id(harness, dataset, task, repeat)
            try:
                run = load_run(expected_id)
            except FileNotFoundError as exc:
                raise ValueError(
                    f"Archived run is missing: {expected_id} ({task.id}, repeat {repeat})"
                ) from exc
            if (
                run.run_id != expected_id
                or run.task_id != task.id
                or run.harness_sha != harness.sha
                or run.fixture_sha
                != get_adapter(harness.manifest.adapter).fixture_sha(dataset.fixture_dir)
                or run.mode != "fresh"
            ):
                raise ValueError(f"Archived run identity mismatch: {expected_id}")
            sample.append(ScoredRun(task=task, run=run, score=score_run(task, run)))
        samples.append(sample)
    _validate_sample_pool(harness, dataset, samples)
    return samples


def calibrate_noise(
    harness: Harness,
    dataset: Dataset,
    gate: GatePolicy,
    *,
    trials: int = 20,
) -> NoiseCalibration:
    """Run independent A/A trials with non-overlapping repeat indices.

    This calls an agent twice per trial.  Callers must budget for
    ``2 * trials * adapter.repeats * len(dataset.tasks)`` task executions.
    """
    if trials < 1:
        raise ValueError("Noise calibration needs at least one trial")
    if dataset.split not in ("dev", "selection"):
        raise ValueError("Noise calibration only accepts public splits")
    adapter = get_adapter(harness.manifest.adapter)
    reports = []
    for index in range(trials):
        offset = index * 2 * adapter.repeats
        reports.append(
            build_report(
                evaluate_repeats(harness, dataset, offset=offset),
                evaluate_repeats(harness, dataset, offset=offset + adapter.repeats),
                dataset,
                deterministic=adapter.deterministic,
            )
        )
    return summarize_noise(harness, dataset, reports, gate.selection, adapter.repeats)
