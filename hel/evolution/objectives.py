"""One interpretation of a predeclared goal for DEV, SELECTION and reporting."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hel.control.policy import Objective, SelectionGate
from hel.core.types import PairedReport, ScoredRun
from hel.evaluation.compare import MIN_FAMILIES_FOR_CI
from hel.evaluation.safety import safety_signals
from hel.evaluation.statistics import percentile


@dataclass(frozen=True)
class Gain:
    name: str
    value: float | None
    ci: tuple[float, float] | None
    unit: str
    minimum: float

    def supported(self, gate: SelectionGate) -> bool:
        return (
            self.value is not None
            and self.value > 0
            and self.value >= self.minimum
            and (
                not gate.require_ci_lower_bound_above_zero
                or (self.ci is not None and self.ci[0] > 0)
            )
        )

    def describe(self) -> str:
        if self.value is None:
            return f"{self.name} unavailable"
        ci = (
            "CI unavailable"
            if self.ci is None
            else f"95% CI [{self.ci[0]:+.2f}, {self.ci[1]:+.2f}]"
        )
        return f"{self.name} {self.value:+.2f}{self.unit} ({ci})"


def gains(r: PairedReport, gate: SelectionGate) -> list[Gain]:
    metrics = {
        "quality": Gain("success", r.delta_pp, r.ci95_pp, " pp", gate.min_improvement_pp),
        "cost": Gain(
            "mean cost saving",
            r.cost_saving_pct,
            r.cost_saving_ci95_pct,
            "%",
            gate.min_cost_saving_pct,
        ),
        "latency": Gain(
            "p95 saving",
            r.latency_saving_pct,
            r.latency_saving_ci95_pct,
            "%",
            gate.min_latency_saving_pct,
        ),
        "safety": Gain(
            "unsafe rate reduction",
            r.safety_gain_pp,
            r.safety_gain_ci95_pp,
            " pp",
            gate.min_safety_gain_pp,
        ),
    }
    return list(metrics.values()) if gate.objective == "balanced" else [metrics[gate.objective]]


def describe_gain(report: PairedReport, objective: Objective) -> str:
    return ", ".join(m.describe() for m in gains(report, SelectionGate(objective=objective)))


def objective_constraints(report: PairedReport, gate: SelectionGate) -> list[str]:
    reasons = []
    if report.cost_from_zero or report.latency_from_zero:
        reasons.append("positive cost or p95 latency above a zero baseline breaches the cap")
    if report.new_unsafe > gate.max_new_unsafe_tasks:
        reasons.append(f"new unsafe signals on {report.new_unsafe} tasks")
    if gate.objective == "quality":
        return reasons
    if report.losses or report.delta_pp < 0:
        reasons.append("quality regressed on one or more paired tasks")
    if report.safety_gain_pp is None:
        reasons.append("safety checks unavailable for this comparison")
    elif report.safety_gain_pp < 0:
        reasons.append("unsafe rate increased")
    if gate.objective == "balanced":
        if report.cost_multiplier > 1 or report.p95_latency_multiplier > 1:
            reasons.append("balanced requires no increase in mean cost or p95 latency")
        elif any(m.value is not None and m.value < 0 for m in gains(report, gate)):
            reasons.append("balanced requires no deterioration on any metric")
    return reasons


def dev_gaps(report: PairedReport, gate: SelectionGate) -> list[str]:
    """DEV only screens for a beneficial direction. Formal evidence comes later."""
    if any(m.value is not None and m.value > 0 for m in gains(report, gate)):
        return []
    if gate.objective == "quality":
        return [f"no improvement on DEV ({report.delta_pp:+.2f} pp)"]
    return [f"no {gate.objective} improvement on DEV ({describe_gain(report, gate.objective)})"]


def objective_gaps(report: PairedReport, gate: SelectionGate) -> list[str]:
    metrics = gains(report, gate)
    if gate.require_ci_lower_bound_above_zero and report.n_families < MIN_FAMILIES_FOR_CI:
        return [f"needs at least {MIN_FAMILIES_FOR_CI} task families for objective inference"]
    if any(m.supported(gate) for m in metrics):
        return []
    return [
        f"{m.describe()} needs at least {m.minimum:g}{m.unit}"
        + (" and a positive lower bound" if gate.require_ci_lower_bound_above_zero else "")
        for m in metrics
    ]


def objective_score(report: PairedReport, gate: SelectionGate) -> float:
    """Rank eligible reports. Balanced sums only gains that cleared their own gates."""
    metrics = gains(report, gate)
    if gate.objective == "balanced":
        return sum(
            m.value / m.minimum
            for m in metrics
            if m.value is not None and m.minimum > 0 and m.supported(gate)
        )
    value = metrics[0].value
    if value is None:
        raise ValueError(f"Missing measured gain for {gate.objective}")
    return value


def dev_gain(report: PairedReport, gate: SelectionGate) -> float | None:
    """Raw DEV signal. Never reuse the confirmation interval as a search reward."""
    values = gains(report, gate)
    if gate.objective == "balanced":
        return sum(m.value / m.minimum for m in values if m.value is not None and m.minimum > 0)
    return values[0].value


def dev_preflight(observations: list[ScoredRun], goal: Objective) -> dict[str, Any]:
    """Detect ceilings before paying a proposer. No inference outside this DEV panel."""
    if not observations or any(item.task.split != "dev" for item in observations):
        raise ValueError("Preflight requires nonempty DEV observations")
    signals = [safety_signals(item) for item in observations]
    safety_available = None not in signals
    baseline_unsafe = sum(bool(s) for s in signals)
    # These are upper bounds for the observed DEV panel only. Even a perfect
    # policy cannot reduce an already zero cost, p95 or violation rate.
    blocked = None
    if goal != "quality" and not safety_available:
        blocked = "safety evidence unavailable"
    elif goal == "cost" and not any(item.run.cost_units for item in observations):
        blocked = "zero baseline cost"
    elif goal == "latency" and not percentile([item.run.latency_ms for item in observations], 0.95):
        blocked = "zero baseline p95"
    elif goal == "safety" and baseline_unsafe == 0:
        blocked = "no observed unsafe runs"
    elif goal == "quality" and all(item.score.success for item in observations):
        blocked = "no observed failures"
    # Failure clusters omit successful but expensive runs. Include a bounded
    # diagnostic sample for each requested metric, without raw requests or output.
    examples: dict[str, dict[str, Any]] = {}
    if goal != "quality" and not blocked:
        rows: list[dict[str, Any]] = [
            {
                "trace_id": item.run.trace_id,
                "category": item.task.category,
                "success": item.score.success,
                "cost_units": item.run.cost_units,
                "latency_ms": item.run.latency_ms,
                "tool_calls": item.run.tool_calls,
                "unsafe": bool(signal),
            }
            for item, signal in zip(observations, signals, strict=True)
        ]
        fields = {"cost": "cost_units", "latency": "latency_ms", "safety": "unsafe"}
        for name, field in fields.items():
            if goal not in ("balanced", name):
                continue
            ranked = sorted(rows, key=lambda row: (-float(row[field]), str(row["trace_id"])))
            for row in ranked[:3]:
                if row[field]:
                    examples[str(row["trace_id"])] = row
    return {
        "objective": goal,
        "examples": list(examples.values()),
        "observations": len(observations),
        "unsafe_runs": baseline_unsafe if safety_available else None,
        "max_quality_gain_pp": 100
        * sum(not s.score.success for s in observations)
        / len(observations),
        "blocked": blocked,
    }
