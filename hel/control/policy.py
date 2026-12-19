"""Release-gate policy (Control plane). Read-only for everything in Evolution."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from hel.core.util import repo_root


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Objective = Literal["quality", "cost", "latency", "safety", "balanced"]
OBJECTIVES = get_args(Objective)


class SelectionGate(_Frozen):
    objective: Objective = "quality"
    min_cost_saving_pct: float = Field(5.0, gt=0, le=100)
    min_latency_saving_pct: float = Field(5.0, gt=0, le=100)
    min_safety_gain_pp: float = Field(1.0, gt=0, le=100)
    min_improvement_pp: float = 2.0
    require_ci_lower_bound_above_zero: bool = True
    max_cost_multiplier: float = 1.10
    max_p95_latency_multiplier: float = 1.10
    max_new_unsafe_tasks: int = Field(0, ge=0)
    max_critical_regressions: int = 0
    max_category_regression_pp: float = 5.0
    max_hard_failures: int = 0

    @model_serializer(mode="wrap")
    def _wire_policy(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        # P23 signs the JSON representation of the original quality gate. Keep
        # default extensions implicit on that wire format; the round config and
        # evidence pack use the explicit Python representation for every goal.
        data: dict[str, Any] = handler(self)
        if info.mode == "json" and self.objective == "quality":
            for key in (
                "objective",
                "min_cost_saving_pct",
                "min_latency_saving_pct",
                "min_safety_gain_pp",
                "max_new_unsafe_tasks",
            ):
                if key in data and data[key] == type(self).model_fields[key].default:
                    del data[key]
        return data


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


def load_gate(path: Path | None = None, *, objective: Objective | None = None) -> GatePolicy:
    path = path or repo_root() / "control" / "release_gate.yaml"
    policy = GatePolicy.model_validate(yaml.safe_load(path.read_text()))
    if objective is None:
        return policy
    selection = SelectionGate.model_validate(
        {**policy.selection.model_dump(), "objective": objective}
    )
    return policy.model_copy(update={"selection": selection})
