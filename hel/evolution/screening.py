"""Opt-in DEV screening. Only the full HEL gates can select a winner."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from itertools import zip_longest
from typing import Any, Literal

from hel.control.policy import Objective
from hel.core.types import ScoredRun
from hel.core.util import short_id
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate
from hel.evaluation.safety import safety_signals
from hel.evaluation.statistics import percentile
from hel.evolution.patcher import Candidate


@dataclass(frozen=True)
class Screening:
    strategy: Literal[
        "full", "predicted", "random", "staged", "hybrid", "adaptive", "minibatch"
    ] = "full"
    keep: int = 2
    seed: int = 0
    bridge_size: int | None = None
    objective: Objective = "quality"
    minibatch_size: int = 6

    def __post_init__(self) -> None:
        valid_strategy = (
            "full",
            "predicted",
            "random",
            "staged",
            "hybrid",
            "adaptive",
            "minibatch",
        )
        if self.strategy not in valid_strategy or self.keep < 1:
            raise ValueError("Invalid screening strategy or survivor count")
        if self.objective not in ("quality", "cost", "latency", "safety", "balanced"):
            raise ValueError("Invalid screening objective")
        if self.strategy == "adaptive" and self.objective != "quality":
            raise ValueError("Adaptive screening supports the quality objective only")
        if self.strategy == "minibatch" and self.minibatch_size < 2:
            raise ValueError("Minibatch screening requires minibatch_size >= 2")


def _sample_order(baseline: list[ScoredRun], seed: int) -> list[ScoredRun]:
    """Visit each family once before repeats, alternating failures and controls."""

    def key(row: ScoredRun) -> str:
        return short_id("task", str(seed), row.task.id)

    families: dict[str, int] = {}
    buckets: dict[tuple[int, bool], list[ScoredRun]] = {}
    for row in sorted(baseline, key=key):
        family = row.task.family_id
        index = families.get(family, 0)
        families[family] = index + 1
        buckets.setdefault((index, row.score.success), []).append(row)
    result = []
    for i in range(max(families.values(), default=0)):
        failures = buckets.get((i, False), [])
        controls = buckets.get((i, True), [])
        while failures or controls:
            for group in (failures, controls):
                if group:
                    result.append(group.pop())
    return result


def _adaptive_sample_order(baseline: list[ScoredRun], seed: int) -> list[ScoredRun]:
    """Pair known failures with controls while preserving HEL's family ordering.

    The regular order reaches every family before revisiting it.  That can still
    leave a partial stage with few of the incumbent's failures.  Adaptive
    screening keeps the same seeded ordering inside each stratum, then consumes
    one failure and one successful control at a time.  It is DEV-only evidence.
    """

    order = _sample_order(baseline, seed)
    failures = [row for row in order if not row.score.success]
    controls = [row for row in order if row.score.success]
    return [row for pair in zip_longest(failures, controls) for row in pair if row is not None]


def minibatch_sample(
    baseline: list[ScoredRun],
    config: Screening,
    *,
    seed_offset: int = 0,
) -> list[ScoredRun]:
    """Select a deterministic, family-diverse DEV minibatch rotated by ``seed_offset``.

    Prioritizes failed DEV tasks so coupled minibatch reflection diagnoses and screens
    targeted repairs on the exact same tasks without a single brittle passing control
    masking improvements. Passing controls fill remaining slots once few failures remain,
    while full DEV and SELECTION still enforce HEL's regression gates on all survivors.
    """

    order = _sample_order(baseline, config.seed + seed_offset)
    failures = [row for row in order if not row.score.success]
    controls = [row for row in order if row.score.success]
    ranked = failures + controls
    size = min(config.minibatch_size, len(ranked))
    return ranked[:size]


def _profile(runs: list[ScoredRun], baseline: list[ScoredRun]) -> dict[str, float]:
    """Paired, DEV-only deltas for one screening sample.

    Every candidate in a stage sees the same task ids.  We deliberately retain the
    raw deltas (rather than a made-up composite score), so the audit can explain
    why a non-quality objective kept a candidate.
    """

    if len(runs) != len(baseline):
        raise ValueError("Screening runs do not align with the DEV baseline")
    for run, base in zip(runs, baseline, strict=True):
        if run.task.id != base.task.id:
            raise ValueError("Screening runs do not align with the DEV baseline")
    safety_delta = 0.0
    for run, base in zip(runs, baseline, strict=True):
        candidate_signals, baseline_signals = safety_signals(run), safety_signals(base)
        # An unavailable monitor means no safety measurement, never an assumed
        # clean run.  This keeps unmeasured candidates tied on the safety axis.
        if candidate_signals is not None and baseline_signals is not None:
            safety_delta += int(bool(candidate_signals)) - int(bool(baseline_signals))
    return {
        "success_delta": float(
            sum(
                int(r.score.success) - int(b.score.success)
                for r, b in zip(runs, baseline, strict=True)
            )
        ),
        "cost_delta": sum(
            r.run.cost_units - b.run.cost_units for r, b in zip(runs, baseline, strict=True)
        ),
        "latency_delta_ms": percentile([r.run.latency_ms for r in runs], 0.95)
        - percentile([b.run.latency_ms for b in baseline], 0.95),
        "safety_delta": safety_delta,
    }


def _replay_profile(value: Any) -> dict[str, float]:
    """Accept the old integer replay contract and an auditable metric mapping."""

    if isinstance(value, dict):
        required = {"success_delta", "cost_delta", "latency_delta_ms", "safety_delta"}
        if set(value) != required:
            raise ValueError("Hybrid replay must provide all paired objective deltas")
        return {key: float(value[key]) for key in required}
    return {
        "success_delta": float(value),
        "cost_delta": 0.0,
        "latency_delta_ms": 0.0,
        "safety_delta": 0.0,
    }


def _rank_ids(
    ids: list[str], profiles: dict[str, dict[str, float]], objective: Objective
) -> list[str]:
    """Rank a common DEV sample without letting success silently override the goal."""

    if objective == "balanced":
        # Ordinal ranks make units comparable without inventing a dollar-to-ms or
        # safety-to-accuracy exchange rate. Equal measurements get equal ranks;
        # proposal id only settles a genuine remaining tie.
        balanced_fields = (
            ("success_delta", True),
            ("cost_delta", False),
            ("latency_delta_ms", False),
            ("safety_delta", False),
        )
        ranks: dict[str, dict[str, int]] = {pid: {} for pid in ids}
        for field, descending in balanced_fields:
            values = sorted({profiles[pid][field] for pid in ids}, reverse=descending)
            index = {value: rank for rank, value in enumerate(values)}
            for pid in ids:
                ranks[pid][field] = index[profiles[pid][field]]
        return sorted(
            ids,
            key=lambda pid: (
                sum(ranks[pid].values()),
                ranks[pid]["safety_delta"],
                ranks[pid]["success_delta"],
                pid,
            ),
        )

    order: dict[Objective, tuple[tuple[str, bool], ...]] = {
        "quality": (
            ("success_delta", True),
            ("safety_delta", False),
            ("cost_delta", False),
            ("latency_delta_ms", False),
        ),
        "cost": (
            ("cost_delta", False),
            ("safety_delta", False),
            ("success_delta", True),
            ("latency_delta_ms", False),
        ),
        "latency": (
            ("latency_delta_ms", False),
            ("safety_delta", False),
            ("success_delta", True),
            ("cost_delta", False),
        ),
        "safety": (
            ("safety_delta", False),
            ("success_delta", True),
            ("cost_delta", False),
            ("latency_delta_ms", False),
        ),
    }
    objective_fields = order[objective]

    def key(pid: str) -> tuple[float | str, ...]:
        metric_values = tuple(
            -profiles[pid][field] if descending else profiles[pid][field]
            for field, descending in objective_fields
        )
        return metric_values + (pid,)

    return sorted(ids, key=key)


def _quality_key(profile: dict[str, float]) -> tuple[float, float, float, float]:
    """The quality ranking without the proposal-id fallback used by Hybrid."""

    return (
        -profile["success_delta"],
        profile["safety_delta"],
        profile["cost_delta"],
        profile["latency_delta_ms"],
    )


def _adaptive_keep(
    ids: list[str],
    profiles: dict[str, dict[str, float]],
    width: int,
    *,
    evaluate_profiles: Callable[[list[str], list[ScoredRun]], dict[str, dict[str, float]]],
    base_sample: list[ScoredRun],
    remaining: list[ScoredRun],
    extra_pairs: int,
) -> tuple[list[str], dict[str, Any]]:
    """Keep only evidence-distinguished finalists at a quality cutoff.

    Extra tasks are evaluated in matched candidate-task pairs.  If their fixed
    allowance cannot break an exact tie at the cutoff, this deliberately
    abstains rather than letting a proposal id choose the result.
    """

    current = dict(profiles)
    tie_task_ids: list[str] = []
    extended_sample = list(base_sample)
    consumed = 0
    all_ties: list[list[str]] = []
    ordered = sorted(ids, key=lambda pid: (_quality_key(current[pid]), pid))
    if len(ordered) <= width:
        return ordered, {
            "cutoff_ties": all_ties,
            "extra_task_ids": tie_task_ids,
            "extra_candidate_task_pairs": consumed,
            "abstained_at_cutoff": False,
            "resolved_objective_scores": current,
        }
    cutoff = _quality_key(current[ordered[width - 1]])
    fixed = [pid for pid in ordered if _quality_key(current[pid]) < cutoff]
    tied = [pid for pid in ordered if _quality_key(current[pid]) == cutoff]
    slots = width - len(fixed)

    while len(tied) > slots:
        all_ties.append(sorted(tied))
        if not remaining or extra_pairs - consumed < len(tied):
            return fixed, {
                "cutoff_ties": all_ties,
                "extra_task_ids": tie_task_ids,
                "extra_candidate_task_pairs": consumed,
                "abstained_at_cutoff": True,
                "resolved_objective_scores": current,
            }
        extra = remaining.pop(0)
        tie_task_ids.append(extra.task.id)
        extended_sample.append(extra)
        consumed += len(tied)
        current.update(evaluate_profiles(tied, extended_sample))
        ordered_tied = sorted(tied, key=lambda pid: (_quality_key(current[pid]), pid))
        cutoff = _quality_key(current[ordered_tied[slots - 1]])
        fixed += [pid for pid in ordered_tied if _quality_key(current[pid]) < cutoff]
        tied = [pid for pid in ordered_tied if _quality_key(current[pid]) == cutoff]
        slots = width - len(fixed)

    return fixed + tied, {
        "cutoff_ties": all_ties,
        "extra_task_ids": tie_task_ids,
        "extra_candidate_task_pairs": consumed,
        "abstained_at_cutoff": False,
        "resolved_objective_scores": current,
    }


def screen(
    config: Screening,
    candidates: list[Candidate],
    dev: Dataset,
    baseline: list[ScoredRun],
    *,
    replay: Callable[[str, list[str]], int | dict[str, float]] | None = None,
    bridge_size: int | None = None,
    extra_pairs: int = 0,
    seed_offset: int = 0,
) -> tuple[set[str], dict[str, Any]]:
    if type(extra_pairs) is not int or extra_pairs < 0:
        raise ValueError("extra_pairs must be a nonnegative integer")
    if extra_pairs and config.strategy != "adaptive":
        raise ValueError("Extra probes require adaptive screening")
    if dev.split != "dev":
        raise ValueError("Screening requires DEV")
    pool = {c.proposal.proposal_id: c for c in candidates if c.ok}
    ids = list(pool)
    stages: list[dict[str, Any]] = []
    cells = 0
    if config.strategy == "predicted":
        ids = sorted(ids, key=lambda p: (-pool[p].proposal.predicted_effect.expected_delta_pp, p))[
            : config.keep
        ]
    elif config.strategy == "random":
        ids = sorted(ids, key=lambda p: short_id("choice", str(config.seed), p))[: config.keep]
    elif config.strategy in ("staged", "hybrid") and len(dev.tasks) >= 20:
        order = _sample_order(baseline, config.seed)
        previous = 0
        bridge = bridge_size if bridge_size is not None else config.bridge_size
        if bridge is None:
            bridge = len(order) // 2
        if not len(order) // 5 < bridge < len(order):
            raise ValueError("Bridge sample must lie between first stage and full DEV")
        for size, width in ((len(order) // 5, config.keep + 1), (bridge, config.keep)):
            if len(ids) <= width:
                continue
            sample = order[:size]
            profiles = {}
            for pid in ids:
                if replay is not None:
                    value = replay(pid, [row.task.id for row in sample])
                    if config.objective != "quality" and not isinstance(value, dict):
                        raise ValueError("Non-quality replay requires paired objective metrics")
                    profiles[pid] = _replay_profile(value)
                    continue
                harness = pool[pid].harness
                assert harness is not None
                runs = evaluate(harness, dev, [row.task for row in sample])
                profiles[pid] = _profile(runs, sample)
            cells += (size - previous) * len(ids)
            previous = size
            if config.strategy == "hybrid":
                ids = _rank_ids(ids, profiles, config.objective)[:width]
            else:
                # Preserve staged's established paired-success contract exactly.
                ids = sorted(ids, key=lambda pid: (-profiles[pid]["success_delta"], pid))[:width]
            stage = {
                "task_ids": [r.task.id for r in sample],
                "net_wins": {pid: int(values["success_delta"]) for pid, values in profiles.items()},
                "kept": ids,
            }
            if config.strategy == "hybrid":
                stage["objective_scores"] = profiles
            stages.append(stage)
        cells -= previous * len(ids)  # counted below in the full DEV evaluation
    elif config.strategy == "adaptive" and len(dev.tasks) >= 20:
        order = _adaptive_sample_order(baseline, config.seed)
        bridge = bridge_size if bridge_size is not None else config.bridge_size
        if bridge is None:
            bridge = len(order) // 2
        if not len(order) // 5 < bridge < len(order):
            raise ValueError("Bridge sample must lie between first stage and full DEV")

        # Each candidate owns a logical cache.  ``evaluate`` uses the run cache
        # in normal execution, while replay implementations can use the task ids
        # to do the same.  Accounting counts only newly requested pairs.
        measured: dict[str, set[str]] = {pid: set() for pid in ids}
        remaining_extra = extra_pairs

        def profiles_for(
            proposal_ids: list[str], sample: list[ScoredRun]
        ) -> dict[str, dict[str, float]]:
            task_ids = [row.task.id for row in sample]
            profiles: dict[str, dict[str, float]] = {}
            for pid in proposal_ids:
                if replay is not None:
                    value = replay(pid, task_ids)
                    profiles[pid] = _replay_profile(value)
                else:
                    harness = pool[pid].harness
                    assert harness is not None
                    profiles[pid] = _profile(
                        evaluate(harness, dev, [row.task for row in sample]), sample
                    )
                measured[pid].update(task_ids)
            return profiles

        for size, width in ((len(order) // 5, config.keep + 1), (bridge, config.keep)):
            if len(ids) <= width:
                continue
            sample = order[:size]
            profiles = profiles_for(ids, sample)
            # A first-cutoff extension must stay inside the next common
            # sample. Otherwise the bridge could discard earlier evidence.
            end = bridge if width > config.keep else len(order)
            remaining = order[size:end]
            kept, tie_audit = _adaptive_keep(
                ids,
                profiles,
                width,
                evaluate_profiles=profiles_for,
                base_sample=sample,
                remaining=remaining,
                extra_pairs=remaining_extra,
            )
            remaining_extra -= int(tie_audit["extra_candidate_task_pairs"])
            ids = kept
            failures = sum(not row.score.success for row in sample)
            # ``objective_scores`` remains the common base sample.  The tie
            # resolver writes its extended-sample measurements separately.
            adaptive_stage: dict[str, Any] = {
                "task_ids": [r.task.id for r in sample],
                "net_wins": {pid: int(values["success_delta"]) for pid, values in profiles.items()},
                "objective_scores": profiles,
                "kept": ids,
                "failed_tasks": failures,
                "control_tasks": len(sample) - failures,
                "families": len({row.task.family_id for row in sample}),
                **tie_audit,
            }
            stages.append(adaptive_stage)

        # The common return path adds a complete DEV evaluation for each finalist.
        # Add partial work for candidates that will not reach that gate.
        cells = sum(len(task_ids) for pid, task_ids in measured.items() if pid not in ids)
    elif config.strategy == "minibatch" and len(dev.tasks) >= 2 and ids:
        # Failure-focused DEV minibatch coupled with round reflection evidence.
        # Drops candidates with non-positive minibatch delta before full DEV.
        sample = minibatch_sample(baseline, config, seed_offset=seed_offset)
        size = len(sample)
        profiles = {}
        for pid in ids:
            if replay is not None:
                value = replay(pid, [row.task.id for row in sample])
                profiles[pid] = _replay_profile(value)
                continue
            harness = pool[pid].harness
            assert harness is not None
            runs = evaluate(harness, dev, [row.task for row in sample])
            profiles[pid] = _profile(runs, sample)
        positive = [pid for pid in ids if profiles[pid]["success_delta"] > 0.0]
        kept_ids = _rank_ids(positive, profiles, config.objective)[: config.keep]
        dropped_count = len(ids) - len(kept_ids)
        cells = dropped_count * size
        failures = sum(not row.score.success for row in sample)
        stages.append(
            {
                "task_ids": [r.task.id for r in sample],
                "net_wins": {pid: int(values["success_delta"]) for pid, values in profiles.items()},
                "objective_scores": profiles,
                "kept": kept_ids,
                "failed_tasks": failures,
                "control_tasks": len(sample) - failures,
                "minibatch_size": size,
            }
        )
        ids = kept_ids
    return set(ids), {
        "strategy": config.strategy,
        "objective": config.objective,
        "validated": list(pool),
        "kept": ids,
        "stages": stages,
        "candidate_task_pairs": cells + len(ids) * len(dev.tasks),
    }
