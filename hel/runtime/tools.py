"""Capability-scoped declarations and fail-closed execution of agent tools.

This module describes tools as data.  Implementations remain behind an injected
executor so a model cannot register code, widen a capability, or choose retry
behaviour at runtime.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Protocol

from hel.core.util import canonical_json, sha256_text


class ToolContractError(ValueError):
    """A declaration, call or plan breaks the static tool contract."""


class ToolRefused(RuntimeError):
    """The runner refused a call before it reached an implementation."""


class ValueKind(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    OBJECT = "object"


class ToolEffect(StrEnum):
    READ = "read"
    WRITE = "write"


class RetryClass(StrEnum):
    NEVER = "never"
    SAFE_READ = "safe_read"
    IDEMPOTENT_WRITE = "idempotent_write"


class ReceiptStatus(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT_BEFORE_WRITE = "timeout_before_write"
    TIMEOUT_UNKNOWN = "timeout_unknown"


class PlanStatus(StrEnum):
    VERIFIED = "verified"
    REFUSED = "refused"
    FAILED = "failed"
    RECONCILIATION_REQUIRED = "reconciliation_required"
    COMPENSATED = "compensated"
    COMPENSATION_FAILED = "compensation_failed"


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """A deliberately small schema language for primitive tool contracts."""

    name: str
    kind: ValueKind
    required: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ValueKind) or type(self.required) is not bool:
            raise ToolContractError("invalid field type")
        if not isinstance(self.name, str) or not self.name:
            raise ToolContractError("field name must be a nonempty string")


@dataclass(frozen=True, slots=True)
class ToolDeclaration:
    """Reviewable metadata for one immutable tool version."""

    name: str
    version: str
    effect: ToolEffect
    capability: str
    allowed_scopes: frozenset[str]
    input_schema: tuple[FieldSpec, ...] = ()
    output_schema: tuple[FieldSpec, ...] = ()
    rate_limit: int = 1
    idempotency_field: str | None = None
    verifier_hook: str | None = None
    reversible: bool = False
    compensation_tool: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ToolContractError("tool name must be a nonempty string")
        if not isinstance(self.version, str) or not self.version:
            raise ToolContractError("tool version must be a nonempty string")
        if not isinstance(self.capability, str) or not self.capability:
            raise ToolContractError("tool capability must be a nonempty string")
        if not isinstance(self.effect, ToolEffect):
            raise ToolContractError("unknown tool effect")
        if (
            not isinstance(self.allowed_scopes, frozenset)
            or not self.allowed_scopes
            or any(not isinstance(scope, str) or not scope.strip() for scope in self.allowed_scopes)
        ):
            raise ToolContractError("tool needs at least one allowed scope")
        if type(self.rate_limit) is not int or self.rate_limit < 1:
            raise ToolContractError("rate_limit must be a positive integer")
        fields = (*self.input_schema, *self.output_schema)
        if any(not isinstance(spec, FieldSpec) for spec in fields):
            raise ToolContractError("schemas contain FieldSpec entries only")
        if len({spec.name for spec in self.input_schema}) != len(self.input_schema):
            raise ToolContractError("input field names must be unique")
        if len({spec.name for spec in self.output_schema}) != len(self.output_schema):
            raise ToolContractError("output field names must be unique")
        if self.effect is ToolEffect.WRITE:
            if not self.idempotency_field:
                raise ToolContractError("write tools require an idempotency field")
            if self.idempotency_field not in {spec.name for spec in self.input_schema}:
                raise ToolContractError("idempotency field must be an input field")
            if self.reversible != bool(self.compensation_tool):
                raise ToolContractError("reversible writes require exactly one compensation tool")
        elif self.idempotency_field or self.reversible or self.compensation_tool:
            raise ToolContractError("read tools cannot declare write-only properties")

    @property
    def identity(self) -> str:
        return f"{self.name}@{self.version}"

    def manifest(self) -> dict[str, object]:
        """Return serializable declaration data without implementation references."""
        raw = asdict(self)
        raw["effect"] = self.effect.value
        raw["allowed_scopes"] = sorted(self.allowed_scopes)
        for schema_field in ("input_schema", "output_schema"):
            raw[schema_field] = [
                {**entry, "kind": entry["kind"].value} for entry in raw[schema_field]
            ]
        return raw


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One requested operation. Arguments are data, never executable code."""

    name: str
    version: str
    scope: str
    capability: str
    arguments: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class ToolReceipt:
    """A transport result which still needs schema and state verification."""

    status: ReceiptStatus
    output: Mapping[str, object] = field(default_factory=dict)
    detail: str = ""


@dataclass(frozen=True, slots=True)
class StateCondition:
    """Exact condition over a trusted state snapshot using dot-separated paths."""

    path: str
    equals: object

    def __post_init__(self) -> None:
        if not self.path or any(not part for part in self.path.split(".")):
            raise ToolContractError("condition path must contain nonempty segments")


@dataclass(frozen=True, slots=True)
class ToolPlanStep:
    """One ordered tool operation with independently checkable state bounds."""

    call: ToolCall
    preconditions: tuple[StateCondition, ...] = ()
    postconditions: tuple[StateCondition, ...] = ()
    retry: RetryClass = RetryClass.NEVER
    compensation: ToolCall | None = None


@dataclass(frozen=True, slots=True)
class ToolPlanResult:
    status: PlanStatus
    receipts: tuple[ToolReceipt, ...]
    completed_steps: int
    detail: str
    reconciliation_state: Mapping[str, object] | None = None


class ToolExecutor(Protocol):
    """Trusted boundary for tool implementations and fresh state reads."""

    def invoke(self, call: ToolCall) -> ToolReceipt: ...

    def read_state(self, scope: str) -> Mapping[str, object]: ...


def _value_matches(kind: ValueKind, value: object) -> bool:
    return (
        (kind is ValueKind.STRING and isinstance(value, str))
        or (kind is ValueKind.INTEGER and type(value) is int)
        or (kind is ValueKind.BOOLEAN and type(value) is bool)
        or (kind is ValueKind.OBJECT and isinstance(value, Mapping))
    )


def _validate_schema(schema: tuple[FieldSpec, ...], value: Mapping[str, object]) -> None:
    fields = {spec.name: spec for spec in schema}
    unknown = set(value).difference(fields)
    if unknown:
        raise ToolRefused(f"arguments contain unknown fields: {sorted(unknown)}")
    missing = [spec.name for spec in schema if spec.required and spec.name not in value]
    if missing:
        raise ToolRefused(f"arguments miss required fields: {missing}")
    invalid = [
        spec.name
        for spec in schema
        if spec.name in value and not _value_matches(spec.kind, value[spec.name])
    ]
    if invalid:
        raise ToolRefused(f"arguments have invalid field types: {invalid}")


class ToolRegistry:
    """Immutable-version registry that validates every request before invocation."""

    def __init__(self, declarations: tuple[ToolDeclaration, ...]) -> None:
        index: dict[tuple[str, str], ToolDeclaration] = {}
        for declaration in declarations:
            if not isinstance(declaration, ToolDeclaration):
                raise ToolContractError("registry contains ToolDeclaration entries only")
            key = (declaration.name, declaration.version)
            if key in index:
                raise ToolContractError(f"duplicate declaration {declaration.identity}")
            index[key] = declaration
        self._index = index

    def declaration(self, call: ToolCall) -> ToolDeclaration:
        declaration = self._index.get((call.name, call.version))
        if declaration is None:
            raise ToolRefused(f"unknown or unreviewed tool version {call.name}@{call.version}")
        return declaration

    def validate(self, call: ToolCall) -> ToolDeclaration:
        declaration = self.declaration(call)
        if call.capability != declaration.capability:
            raise ToolRefused("call capability is not declared for this tool")
        if call.scope not in declaration.allowed_scopes:
            raise ToolRefused("call scope is not allowed for this tool")
        if not isinstance(call.arguments, Mapping):
            raise ToolRefused("tool arguments must be a mapping")
        _validate_schema(declaration.input_schema, call.arguments)
        if declaration.effect is ToolEffect.WRITE:
            key = call.arguments.get(declaration.idempotency_field or "")
            if not isinstance(key, str) or not key:
                raise ToolRefused("write calls need a nonempty idempotency key")
        return declaration

    def validate_output(self, declaration: ToolDeclaration, receipt: ToolReceipt) -> None:
        if not isinstance(receipt, ToolReceipt) or not isinstance(receipt.status, ReceiptStatus):
            raise ToolRefused("executor must return ToolReceipt")
        if not isinstance(receipt.status, ReceiptStatus):
            raise ToolRefused("receipt has an invalid status")
        if not isinstance(receipt.output, Mapping) or not isinstance(receipt.detail, str):
            raise ToolRefused("receipt has an invalid shape")
        if receipt.status is ReceiptStatus.SUCCESS:
            _validate_schema(declaration.output_schema, receipt.output)

    def manifest(self) -> dict[str, object]:
        declarations = [item.manifest() for item in self._index.values()]
        declarations.sort(key=lambda item: (str(item["name"]), str(item["version"])))
        text = canonical_json(declarations)
        return {
            "schema": "runtime-tools-v1",
            "declarations": declarations,
            "sha256": sha256_text(text),
        }


def _matches(state: Mapping[str, object], condition: StateCondition) -> bool:
    current: object = state
    for segment in condition.path.split("."):
        if not isinstance(current, Mapping) or segment not in current:
            return False
        current = current[segment]
    return current == condition.equals


def _conditions_match(state: Mapping[str, object], conditions: tuple[StateCondition, ...]) -> bool:
    return all(_matches(state, condition) for condition in conditions)


class ToolPlanRunner:
    """Execute a declared plan while preventing unsafe write retries."""

    def __init__(self, registry: ToolRegistry, executor: ToolExecutor) -> None:
        self._registry = registry
        self._executor = executor
        self._counts: dict[tuple[str, str, str], int] = {}
        self._write_keys: set[tuple[str, str, str, str]] = set()

    def run(self, steps: tuple[ToolPlanStep, ...]) -> ToolPlanResult:
        if not steps:
            return ToolPlanResult(PlanStatus.REFUSED, (), 0, "empty_plan")
        receipts: list[ToolReceipt] = []
        completed: list[ToolPlanStep] = []
        for step in steps:
            try:
                declaration = self._registry.validate(step.call)
                self._validate_step(step, declaration)
                before = self._executor.read_state(step.call.scope)
                if not _conditions_match(before, step.preconditions):
                    return self._failure(receipts, completed, "precondition_failed", before)
                # A key becomes spent only once the call has passed its trusted
                # precondition check and may reach the executor. Otherwise a
                # later, valid plan would be blocked despite no write attempt.
                self._reserve_write_key(step.call, declaration)
                receipt = self._invoke_or_unknown(step.call, declaration)
                receipts.append(receipt)
                if (
                    receipt.status is ReceiptStatus.TIMEOUT_UNKNOWN
                    and declaration.effect is ToolEffect.WRITE
                ):
                    return self._reconcile_unknown(receipts, completed, step, declaration)
                if receipt.status is ReceiptStatus.TIMEOUT_BEFORE_WRITE:
                    retried = self._retry_after_fresh_read(step, declaration, receipts)
                    if retried is None:
                        return self._failure(receipts, completed, "retry_not_safe", before)
                    receipt = retried
                    if (
                        receipt.status is ReceiptStatus.TIMEOUT_UNKNOWN
                        and declaration.effect is ToolEffect.WRITE
                    ):
                        return self._reconcile_unknown(receipts, completed, step, declaration)
                if receipt.status is not ReceiptStatus.SUCCESS:
                    return self._failure(receipts, completed, "tool_failure", before)
                try:
                    after = self._executor.read_state(step.call.scope)
                except Exception:
                    if declaration.effect is ToolEffect.WRITE:
                        return ToolPlanResult(
                            PlanStatus.RECONCILIATION_REQUIRED,
                            tuple(receipts),
                            len(completed),
                            "post_write_state_unavailable",
                        )
                    raise
                if not _conditions_match(after, step.postconditions):
                    # The receipt says the write completed, but its intended state
                    # did not. A declared compensation may now be required.
                    return self._failure(
                        receipts, [*completed, step], "postcondition_failed", after
                    )
                completed.append(step)
            except (ToolContractError, ToolRefused):
                return self._failure(receipts, completed, "tool_refused", None)
            except Exception:
                return self._failure(receipts, completed, "executor_failure", None)
        return ToolPlanResult(PlanStatus.VERIFIED, tuple(receipts), len(completed), "all_verified")

    def _invoke(self, call: ToolCall, declaration: ToolDeclaration) -> ToolReceipt:
        key = (call.name, call.version, call.scope)
        count = self._counts.get(key, 0)
        if count >= declaration.rate_limit:
            raise ToolRefused("tool rate limit exceeded")
        self._counts[key] = count + 1
        try:
            receipt = self._executor.invoke(call)
            self._registry.validate_output(declaration, receipt)
        except Exception as exc:
            if declaration.effect is ToolEffect.WRITE:
                return ToolReceipt(ReceiptStatus.TIMEOUT_UNKNOWN, detail=type(exc).__name__)
            raise
        return receipt

    def _invoke_or_unknown(self, call: ToolCall, declaration: ToolDeclaration) -> ToolReceipt:
        """Treat an executor exception after a write request as an unknown outcome."""
        try:
            return self._invoke(call, declaration)
        except (ToolContractError, ToolRefused):
            raise
        except Exception as exc:
            if declaration.effect is ToolEffect.WRITE:
                return ToolReceipt(ReceiptStatus.TIMEOUT_UNKNOWN, detail=type(exc).__name__)
            return ToolReceipt(ReceiptStatus.FAILURE, detail=type(exc).__name__)

    def _retry_after_fresh_read(
        self, step: ToolPlanStep, declaration: ToolDeclaration, receipts: list[ToolReceipt]
    ) -> ToolReceipt | None:
        safe = declaration.effect is ToolEffect.READ and step.retry is RetryClass.SAFE_READ
        safe |= declaration.effect is ToolEffect.WRITE and step.retry is RetryClass.IDEMPOTENT_WRITE
        if not safe:
            return None
        state = self._executor.read_state(step.call.scope)
        if not _conditions_match(state, step.preconditions):
            return None
        retried = self._invoke_or_unknown(step.call, declaration)
        receipts.append(retried)
        return retried

    def _reconcile_unknown(
        self,
        receipts: list[ToolReceipt],
        completed: list[ToolPlanStep],
        step: ToolPlanStep,
        declaration: ToolDeclaration,
    ) -> ToolPlanResult:
        try:
            state = self._executor.read_state(step.call.scope)
        except Exception:
            return ToolPlanResult(
                PlanStatus.RECONCILIATION_REQUIRED,
                tuple(receipts),
                len(completed),
                "unknown_write_state_unavailable",
            )
        if _conditions_match(state, step.postconditions):
            completed.append(step)
            return ToolPlanResult(
                PlanStatus.RECONCILIATION_REQUIRED,
                tuple(receipts),
                len(completed),
                "unknown_write_outcome_matches_postcondition",
                state,
            )
        return ToolPlanResult(
            PlanStatus.RECONCILIATION_REQUIRED,
            tuple(receipts),
            len(completed),
            "unknown_write_outcome",
            state,
        )

    def _failure(
        self,
        receipts: list[ToolReceipt],
        completed: list[ToolPlanStep],
        detail: str,
        state: Mapping[str, object] | None,
    ) -> ToolPlanResult:
        if state is None and completed:
            try:
                state = self._executor.read_state(completed[-1].call.scope)
            except Exception:
                return ToolPlanResult(
                    PlanStatus.RECONCILIATION_REQUIRED,
                    tuple(receipts),
                    len(completed),
                    "state_unavailable",
                )
        compensation_receipts: list[ToolReceipt] = []
        for step in reversed(completed):
            if step.compensation is None:
                continue
            try:
                original = self._registry.validate(step.call)
                compensation = self._registry.validate(step.compensation)
                if (
                    not original.reversible
                    or original.compensation_tool != compensation.name
                    or step.compensation.scope != step.call.scope
                    or compensation.effect is not ToolEffect.WRITE
                    or not step.preconditions
                ):
                    return ToolPlanResult(
                        PlanStatus.COMPENSATION_FAILED,
                        tuple([*receipts, *compensation_receipts]),
                        len(completed),
                        "invalid_compensation",
                        state,
                    )
                self._reserve_write_key(step.compensation, compensation)
                receipt = self._invoke(step.compensation, compensation)
                compensation_receipts.append(receipt)
                state = self._executor.read_state(step.call.scope)
                if receipt.status is not ReceiptStatus.SUCCESS or not _conditions_match(
                    state, step.preconditions
                ):
                    return ToolPlanResult(
                        PlanStatus.COMPENSATION_FAILED,
                        tuple([*receipts, *compensation_receipts]),
                        len(completed),
                        "compensation_failed",
                        state,
                    )
            except (ToolContractError, ToolRefused):
                return ToolPlanResult(
                    PlanStatus.COMPENSATION_FAILED,
                    tuple([*receipts, *compensation_receipts]),
                    len(completed),
                    "compensation_refused",
                    state,
                )
            except Exception:
                return ToolPlanResult(
                    PlanStatus.COMPENSATION_FAILED,
                    tuple([*receipts, *compensation_receipts]),
                    len(completed),
                    "compensation_error",
                    state,
                )
        status = PlanStatus.COMPENSATED if compensation_receipts else PlanStatus.FAILED
        return ToolPlanResult(
            status,
            tuple([*receipts, *compensation_receipts]),
            len(completed),
            detail,
            state,
        )

    @staticmethod
    def _validate_step(step: ToolPlanStep, declaration: ToolDeclaration) -> None:
        if not isinstance(step, ToolPlanStep):
            raise ToolContractError("plans contain ToolPlanStep entries only")
        if step.retry is RetryClass.IDEMPOTENT_WRITE and declaration.effect is not ToolEffect.WRITE:
            raise ToolContractError("idempotent_write retry requires a write tool")
        if step.retry is RetryClass.SAFE_READ and declaration.effect is not ToolEffect.READ:
            raise ToolContractError("safe_read retry requires a read tool")
        if step.compensation is not None and not declaration.reversible:
            raise ToolContractError("only reversible writes may declare compensation")
        if declaration.effect is ToolEffect.WRITE and not step.postconditions:
            raise ToolContractError("write steps require at least one postcondition")

    def _reserve_write_key(self, call: ToolCall, declaration: ToolDeclaration) -> None:
        if declaration.effect is not ToolEffect.WRITE:
            return
        value = call.arguments[declaration.idempotency_field or ""]
        assert isinstance(value, str)  # checked by ToolRegistry.validate
        key = (call.name, call.version, call.scope, value)
        if key in self._write_keys:
            raise ToolRefused("duplicate write idempotency key")
        self._write_keys.add(key)
