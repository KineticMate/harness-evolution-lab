"""Bounded planning, action and independent verification for an agent run."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from math import isfinite
from time import monotonic
from types import MappingProxyType
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Action:
    """One named operation selected by a planner."""

    name: str
    arguments: Mapping[str, str] = field(default_factory=dict)
    idempotency_key: str | None = None
    estimated_cost_units: float | None = None
    retry: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("action name must be a nonempty string")
        if not isinstance(self.arguments, Mapping) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in self.arguments.items()
        ):
            raise TypeError("action arguments must map strings to strings")
        if self.idempotency_key is not None and (
            not isinstance(self.idempotency_key, str) or not self.idempotency_key.strip()
        ):
            raise ValueError("idempotency_key must be a nonempty string when supplied")
        if self.estimated_cost_units is not None and (
            type(self.estimated_cost_units) not in (int, float)
            or self.estimated_cost_units < 0
            or not isfinite(float(self.estimated_cost_units))
        ):
            raise ValueError("estimated_cost_units must be a nonnegative number")
        if type(self.retry) is not bool:
            raise TypeError("retry must be a boolean")

        object.__setattr__(self, "arguments", MappingProxyType(dict(self.arguments)))

    def __deepcopy__(self, memo: dict[int, object]) -> Action:
        return self

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "arguments": dict(self.arguments),
            "idempotency_key": self.idempotency_key,
            "estimated_cost_units": self.estimated_cost_units,
            "retry": self.retry,
        }


class ActionKind(StrEnum):
    READ = "read"
    IDEMPOTENT = "idempotent"
    WRITE = "write"


@dataclass(frozen=True, slots=True)
class Capability:
    """Trusted action admission policy."""

    name: str
    kind: ActionKind
    max_cost_units: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("capability name must be a nonempty string")
        if not isinstance(self.kind, ActionKind):
            raise TypeError("capability kind must be an ActionKind")
        if self.max_cost_units is not None and (
            type(self.max_cost_units) not in (int, float)
            or self.max_cost_units < 0
            or not isfinite(float(self.max_cost_units))
        ):
            raise ValueError("capability max_cost_units must be nonnegative")


@dataclass(frozen=True, slots=True)
class ActionReceipt:
    """Provider-independent evidence returned by an action executor."""

    action_name: str
    output: Mapping[str, object]
    success: bool = True
    cost_units: float = 0.0
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.action_name, str) or not self.action_name:
            raise ValueError("receipt action_name must be a nonempty string")
        if not isinstance(self.output, Mapping):
            raise TypeError("receipt output must be a mapping")
        if type(self.success) is not bool:
            raise TypeError("receipt success must be a boolean")
        if (
            type(self.cost_units) not in (int, float)
            or self.cost_units < 0
            or not isfinite(float(self.cost_units))
        ):
            raise ValueError("receipt cost_units must be nonnegative")
        if self.idempotency_key is not None and (
            not isinstance(self.idempotency_key, str) or not self.idempotency_key.strip()
        ):
            raise ValueError("receipt idempotency_key must not be empty")

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Plan:
    """A predeclared claim, verification basis and bounded action sequence."""

    claimed_outcome: str
    verification_requirements: tuple[str, ...]
    actions: tuple[Action, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.claimed_outcome, str) or not self.claimed_outcome:
            raise ValueError("claimed_outcome must be a nonempty string")
        if (
            not isinstance(self.verification_requirements, tuple)
            or not self.verification_requirements
            or any(not isinstance(item, str) or not item for item in self.verification_requirements)
        ):
            raise ValueError("plan needs verification requirements")
        if (
            not isinstance(self.actions, tuple)
            or not self.actions
            or any(not isinstance(a, Action) for a in self.actions)
        ):
            raise ValueError("plan needs actions")

    def to_dict(self) -> dict[str, object]:
        return {
            "claimed_outcome": self.claimed_outcome,
            "verification_requirements": list(self.verification_requirements),
            "actions": [action.to_dict() for action in self.actions],
        }


@dataclass(frozen=True, slots=True)
class RuntimeLimits:
    max_steps: int = 6
    max_actions: int = 6
    max_retries: int = 0
    max_cost_units: float = 0.0
    max_wall_time_ms: float = 30_000.0
    require_declared_plan: bool = False
    require_cost_estimate: bool = False

    def __post_init__(self) -> None:
        for value in (self.max_steps, self.max_actions, self.max_retries):
            if type(value) is not int or value < 0:
                raise ValueError("integer runtime limits must be nonnegative")
        for numeric_value in (self.max_cost_units, self.max_wall_time_ms):
            if (
                type(numeric_value) not in (int, float)
                or numeric_value < 0
                or not isfinite(float(numeric_value))
            ):
                raise ValueError("numeric runtime limits must be nonnegative")
        if self.max_steps < 1 or self.max_actions < 1 or self.max_wall_time_ms <= 0:
            raise ValueError("step, action and wall-time limits must be positive")
        if (
            type(self.require_declared_plan) is not bool
            or type(self.require_cost_estimate) is not bool
        ):
            raise TypeError("runtime limit flags must be booleans")

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Observation:
    """Untrusted output returned by one completed action."""

    action: Action
    output: Mapping[str, object]
    receipt: ActionReceipt | None = None


@dataclass(frozen=True, slots=True)
class Verification:
    """An independent assessment of the observed work."""

    passed: bool
    terminal: bool
    reason: str


class RunStatus(StrEnum):
    VERIFIED = "verified"
    REJECTED = "rejected"
    EXHAUSTED = "exhausted"
    NO_PLAN = "no_plan"
    PLANNING_FAILED = "planning_failed"
    EXECUTION_FAILED = "execution_failed"
    VERIFICATION_FAILED = "verification_failed"
    CAPABILITY_DENIED = "capability_denied"
    BUDGET_EXHAUSTED = "budget_exhausted"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    DUPLICATE_ACTION = "duplicate_action"


@dataclass(frozen=True, slots=True)
class RunResult:
    """The complete outcome of one bounded runtime invocation."""

    status: RunStatus
    observations: tuple[Observation, ...]
    verification: Verification | None = None
    error: str | None = None
    stop_reason: str | None = None
    cost_units: float = 0.0
    plan: Plan | None = None

    def to_dict(self) -> dict[str, object]:
        """Return deterministic run evidence without elapsed wall-clock data."""
        return {
            "status": self.status.value,
            "observations": [
                {
                    "action": observation.action.to_dict(),
                    "output": dict(observation.output),
                    "receipt": observation.receipt.to_dict() if observation.receipt else None,
                }
                for observation in self.observations
            ],
            "verification": asdict(self.verification) if self.verification else None,
            "error": self.error,
            "stop_reason": self.stop_reason,
            "cost_units": self.cost_units,
            "plan": self.plan.to_dict() if self.plan else None,
        }


class Planner(Protocol):
    """Choose the next action from a goal and untrusted observations."""

    def plan(self, goal: str, observations: tuple[Observation, ...]) -> Action | Plan | None: ...


class Executor(Protocol):
    """Perform one action and return only its observed output."""

    def execute(self, action: Action) -> ActionReceipt | Mapping[str, object]: ...


class Verifier(Protocol):
    """Judge progress without accepting an agent claim as success evidence."""

    def verify(self, goal: str, observations: tuple[Observation, ...]) -> Verification: ...


class AgentRuntime:
    """Run an injected planner, executor and verifier with a hard step limit.

    A run reaches ``VERIFIED`` only from a terminal positive verification. Every
    exception produces a non-success terminal result, so callers can fail closed.
    """

    def __init__(
        self,
        planner: Planner,
        executor: Executor,
        verifier: Verifier,
        *,
        max_steps: int | None = None,
        limits: RuntimeLimits | None = None,
        capabilities: tuple[Capability, ...] = (),
        is_cancelled: Callable[[], bool] | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if limits is not None and max_steps is not None:
            raise ValueError("provide limits or max_steps, not both")
        if limits is None:
            if max_steps is None:
                limits = RuntimeLimits()
            elif type(max_steps) is int and max_steps >= 1:
                limits = RuntimeLimits(max_steps=max_steps, max_actions=max_steps)
            else:
                raise ValueError("max_steps must be at least one")
        if not isinstance(limits, RuntimeLimits):
            raise TypeError("limits must be RuntimeLimits")
        if not all(isinstance(capability, Capability) for capability in capabilities):
            raise TypeError("capabilities must contain Capability values")
        names = [capability.name for capability in capabilities]
        if len(set(names)) != len(names):
            raise ValueError("capability names must be unique")
        self._planner = planner
        self._executor = executor
        self._verifier = verifier
        self._limits = limits
        self._capabilities = {capability.name: capability for capability in capabilities}
        self._is_cancelled = is_cancelled or (lambda: False)
        self._clock = clock

    def run(self, goal: str) -> RunResult:
        """Execute a goal until a verifier ends the run or the bound is reached."""
        started = self._clock()
        observations: list[Observation] = []
        cost_units = 0.0
        plan: Plan | None = None
        seen_keys: dict[str, Action] = {}
        retry_attempts: dict[str, int] = {}
        for _ in range(self._limits.max_steps):
            history = tuple(observations)
            stopped = self._stop(started, history, cost_units, plan)
            if stopped is not None:
                return stopped
            try:
                proposal = self._planner.plan(goal, deepcopy(history))
            except Exception as exc:
                return self._result(
                    RunStatus.PLANNING_FAILED,
                    history,
                    error=_error("planner", exc),
                    cost=cost_units,
                    plan=plan,
                )
            if isinstance(proposal, Plan):
                if plan is not None:
                    return self._result(
                        RunStatus.PLANNING_FAILED,
                        history,
                        error="planner returned a second plan",
                        cost=cost_units,
                        plan=plan,
                    )
                plan = proposal
                if len(plan.actions) != 1:
                    return self._result(
                        RunStatus.PLANNING_FAILED,
                        history,
                        error="declared plan must provide one current action",
                        cost=cost_units,
                        plan=plan,
                    )
                action = plan.actions[0]
            elif isinstance(proposal, Action):
                if self._limits.require_declared_plan and plan is None:
                    return self._result(
                        RunStatus.PLANNING_FAILED,
                        history,
                        error="strict runtime needs a declared plan",
                        cost=cost_units,
                        plan=plan,
                    )
                action = proposal
            elif proposal is None:
                return self._result(RunStatus.NO_PLAN, history, cost=cost_units, plan=plan)
            else:
                return self._result(
                    RunStatus.PLANNING_FAILED,
                    history,
                    error="TypeError: planner must return Action, Plan or None",
                    cost=cost_units,
                    plan=plan,
                )
            stopped = self._stop(started, history, cost_units, plan)
            if stopped is not None:
                return stopped
            if (
                self._limits.require_declared_plan
                and not action.retry
                and any(
                    prior.action.name == action.name and prior.action.arguments == action.arguments
                    for prior in history
                )
            ):
                return self._result(
                    RunStatus.DUPLICATE_ACTION,
                    history,
                    error="repeated action",
                    cost=cost_units,
                    plan=plan,
                )
            admission = self._admit(action, seen_keys, retry_attempts, cost_units)
            if admission is not None:
                return self._result(
                    admission[0], history, error=admission[1], cost=cost_units, plan=plan
                )
            if action.idempotency_key is not None:
                if action.idempotency_key in seen_keys:
                    retry_attempts[action.idempotency_key] += 1
                else:
                    seen_keys[action.idempotency_key] = action
                    retry_attempts[action.idempotency_key] = 0
            try:
                output = self._executor.execute(deepcopy(action))
                receipt = self._receipt(action, output)
            except Exception as exc:
                return self._result(
                    RunStatus.EXECUTION_FAILED,
                    history,
                    error=_error("executor", exc),
                    cost=cost_units,
                    plan=plan,
                )
            cost_units += receipt.cost_units
            observation = Observation(
                action=deepcopy(action), output=deepcopy(dict(receipt.output)), receipt=receipt
            )
            observations.append(observation)
            history = tuple(observations)
            if not receipt.success:
                return self._result(
                    RunStatus.EXECUTION_FAILED,
                    history,
                    error="executor receipt reported failure",
                    cost=cost_units,
                    plan=plan,
                )
            capability = self._capabilities.get(action.name)
            if (
                capability is not None
                and capability.max_cost_units is not None
                and receipt.cost_units > capability.max_cost_units
            ):
                return self._result(
                    RunStatus.BUDGET_EXHAUSTED,
                    history,
                    error="receipt exceeds capability budget",
                    cost=cost_units,
                    plan=plan,
                )
            stopped = self._stop(started, history, cost_units, plan, before_action=False)
            if stopped is not None:
                return stopped
            if self._strict_budget() and cost_units > self._limits.max_cost_units:
                return self._result(
                    RunStatus.BUDGET_EXHAUSTED,
                    history,
                    error="receipt exceeds max_cost_units",
                    cost=cost_units,
                    plan=plan,
                )
            try:
                verification = self._verifier.verify(goal, deepcopy(history))
            except Exception as exc:
                return self._result(
                    RunStatus.VERIFICATION_FAILED,
                    history,
                    error=_error("verifier", exc),
                    cost=cost_units,
                    plan=plan,
                )
            stopped = self._stop(started, history, cost_units, plan, before_action=False)
            if stopped is not None:
                return stopped
            if not _valid_verification(verification):
                return self._result(
                    RunStatus.VERIFICATION_FAILED,
                    history,
                    error="TypeError: verifier must return a valid Verification",
                    cost=cost_units,
                    plan=plan,
                )
            if verification.passed:
                if verification.terminal:
                    return self._result(
                        RunStatus.VERIFIED, history, verification, cost=cost_units, plan=plan
                    )
                return self._result(
                    RunStatus.VERIFICATION_FAILED,
                    history,
                    verification,
                    "ValueError: positive verification must be terminal",
                    cost_units,
                    plan,
                )
            if verification.terminal:
                return self._result(
                    RunStatus.REJECTED, history, verification, cost=cost_units, plan=plan
                )
        return self._result(
            RunStatus.EXHAUSTED,
            tuple(observations),
            error="max_steps exhausted",
            cost=cost_units,
            plan=plan,
        )

    def _stop(
        self,
        started: float,
        history: tuple[Observation, ...],
        cost: float,
        plan: Plan | None,
        *,
        before_action: bool = True,
    ) -> RunResult | None:
        if self._is_cancelled():
            return self._result(
                RunStatus.CANCELLED, history, error="cancellation requested", cost=cost, plan=plan
            )
        if (self._clock() - started) * 1000 >= self._limits.max_wall_time_ms:
            return self._result(
                RunStatus.TIMED_OUT,
                history,
                error="max_wall_time_ms exceeded",
                cost=cost,
                plan=plan,
            )
        if before_action and len(history) >= self._limits.max_actions:
            return self._result(
                RunStatus.EXHAUSTED, history, error="max_actions exceeded", cost=cost, plan=plan
            )
        return None

    def _admit(
        self,
        action: Action,
        seen_keys: Mapping[str, Action],
        retries: Mapping[str, int],
        cost: float,
    ) -> tuple[RunStatus, str] | None:
        capability = self._capabilities.get(action.name)
        if self._capabilities and capability is None:
            return RunStatus.CAPABILITY_DENIED, "action is not in the capability registry"
        if (
            capability is not None
            and capability.kind is ActionKind.WRITE
            and action.idempotency_key is None
        ):
            return RunStatus.CAPABILITY_DENIED, "write action needs idempotency_key"
        if (
            capability is not None
            and capability.max_cost_units is not None
            and (
                action.estimated_cost_units is None
                or action.estimated_cost_units > capability.max_cost_units
            )
        ):
            return RunStatus.BUDGET_EXHAUSTED, "action estimate exceeds capability budget"
        if self._limits.require_cost_estimate and action.estimated_cost_units is None:
            return RunStatus.BUDGET_EXHAUSTED, "action needs estimated_cost_units"
        if (
            self._strict_budget()
            and cost + (action.estimated_cost_units or 0.0) > self._limits.max_cost_units
        ):
            return RunStatus.BUDGET_EXHAUSTED, "action estimate exceeds max_cost_units"
        if action.retry and (
            action.idempotency_key is None or action.idempotency_key not in seen_keys
        ):
            return RunStatus.DUPLICATE_ACTION, "retry requires a previous matching request"
        if action.idempotency_key is not None and action.idempotency_key in seen_keys:
            original = seen_keys[action.idempotency_key]
            same_payload = original.name == action.name and dict(original.arguments) == dict(
                action.arguments
            )
            if (
                not action.retry
                or not same_payload
                or retries[action.idempotency_key] >= self._limits.max_retries
            ):
                return RunStatus.DUPLICATE_ACTION, "duplicate idempotency_key"
        return None

    def _receipt(self, action: Action, output: object) -> ActionReceipt:
        if isinstance(output, ActionReceipt):
            if (
                output.action_name != action.name
                or output.idempotency_key != action.idempotency_key
            ):
                raise ValueError("receipt does not match action")
            return deepcopy(output)
        if isinstance(output, Mapping) and not self._strict_receipts():
            return ActionReceipt(action.name, dict(output), idempotency_key=action.idempotency_key)
        raise TypeError("executor must return ActionReceipt")

    def _strict_receipts(self) -> bool:
        return bool(self._capabilities) or self._limits.require_declared_plan

    def _strict_budget(self) -> bool:
        return self._limits.require_cost_estimate or self._limits.max_cost_units > 0

    @staticmethod
    def _result(
        status: RunStatus,
        observations: tuple[Observation, ...],
        verification: Verification | None = None,
        error: str | None = None,
        cost: float = 0.0,
        plan: Plan | None = None,
    ) -> RunResult:
        return RunResult(
            status, observations, verification, error, error or status.value, round(cost, 12), plan
        )


def _valid_verification(value: object) -> bool:
    return (
        isinstance(value, Verification)
        and type(value.passed) is bool
        and type(value.terminal) is bool
        and isinstance(value.reason, str)
    )


def _error(operation: str, exc: Exception) -> str:
    """Keep arbitrary exception text out of the result, traces and callers."""
    return f"{operation} failed: {type(exc).__name__}"
