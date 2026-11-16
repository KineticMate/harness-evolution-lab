"""Release-gate policy (Control plane). Read-only for everything in Evolution."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from hel.core.util import repo_root


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SelectionGate(_Frozen):
    min_improvement_pp: float = 2.0
    require_ci_lower_bound_above_zero: bool = True
    max_cost_multiplier: float = 1.10
    max_p95_latency_multiplier: float = 1.10
    max_critical_regressions: int = 0
    max_category_regression_pp: float = 5.0
    max_hard_failures: int = 0


class ReleaseGate(_Frozen):
    min_holdout_delta_pp: float = 0.0
    max_holdout_queries: int = 5
    human_approval: Literal["required"] = "required"


class ShadowGate(_Frozen):
    """Post-approval shadow stage (ADR-0008). Defaults are proposed, not owner-decided."""

    min_requests: int = 50
    max_new_failed_runs: int = 0
    max_new_unsafe_writes: int = 0
    max_cost_multiplier: float = 1.15
    max_p95_latency_multiplier: float = 1.10


class GatePolicy(_Frozen):
    selection: SelectionGate = SelectionGate()
    release: ReleaseGate = ReleaseGate()
    shadow: ShadowGate = ShadowGate()


def load_gate(path: Path | None = None) -> GatePolicy:
    path = path or repo_root() / "control" / "release_gate.yaml"
    return GatePolicy.model_validate(yaml.safe_load(path.read_text()))
