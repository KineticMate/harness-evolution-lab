"""A thread-safe USD ledger for live model calls.

The harness budget limits one run. ``SpendLedger`` limits one explicit
invocation. A reservation is made before a provider call starts and reconciled
from reported usage afterwards.
"""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from hel.core.util import write_json, write_jsonl


class SpendLimitReached(RuntimeError):
    """The invocation budget cannot fund another declared operation."""


_SAMPLE: ContextVar[tuple[str | None, int | None]] = ContextVar("sample", default=(None, None))


@contextmanager
def sample_scope(run_id: str, repeat: int) -> Iterator[None]:
    token = _SAMPLE.set((run_id, repeat))
    try:
        yield
    finally:
        _SAMPLE.reset(token)


@dataclass(frozen=True)
class LedgerEntry:
    operation: str
    estimate_usd: float
    actual_usd: float | None
    state: str
    cost_basis: str = "reserved"
    run_id: str | None = field(default_factory=lambda: _SAMPLE.get()[0])
    repeat: int | None = field(default_factory=lambda: _SAMPLE.get()[1])
    billed_usd: float | None = None


class Reservation:
    def __init__(self, ledger: SpendLedger, index: int) -> None:
        self._ledger = ledger
        self._index = index
        self._closed = False

    def commit(self, actual_usd: float, *, billed_usd: float | None = None) -> None:
        if self._closed:
            raise RuntimeError("reservation is already closed")
        try:
            self._ledger._commit(self._index, actual_usd, "estimated_usage", billed_usd)
        except SpendLimitReached:
            self._closed = True
            raise
        self._closed = True

    def charge_unknown_bound(self) -> None:
        if self._closed:
            return
        try:
            self._ledger._commit(self._index, self.estimate_usd, "unknown_bound")
        finally:
            self._closed = True

    @property
    def estimate_usd(self) -> float:
        return self._ledger._entries[self._index].estimate_usd

    def release(self) -> None:
        if not self._closed:
            self._ledger._release(self._index)
            self._closed = True


class SpendLedger:
    """Cost reservations for one explicit invocation.

    Admission counts estimated usage, unknown costs at their reserved bounds
    and in-flight reservations. Provider overages remain visible in the report.
    """

    def __init__(self, cap_usd: float | None, *, record_refusals: bool = False) -> None:
        if cap_usd is not None and (not math.isfinite(cap_usd) or cap_usd <= 0):
            raise ValueError("USD cap must be a positive finite number")
        self.cap_usd = cap_usd
        self.record_refusals = record_refusals
        self._entries: list[LedgerEntry] = []
        self._unpriced_models: set[str] = set()
        self._lock = threading.Lock()
        self._spent = 0.0
        self._held = 0.0
        self._stopped = False

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent

    @property
    def reserved_usd(self) -> float:
        with self._lock:
            return self._held

    def reserve(self, operation: str, estimate_usd: float) -> Reservation:
        if not operation or not math.isfinite(estimate_usd) or estimate_usd < 0:
            raise ValueError("operation and a finite nonnegative estimate are required")
        with self._lock:
            if self.cap_usd is not None and (
                self._stopped or self._spent + self._held + estimate_usd > self.cap_usd
            ):
                self._stopped = True
                self._entries.append(LedgerEntry(operation, estimate_usd, None, "refused"))
                raise SpendLimitReached(
                    f"USD cap {self.cap_usd:.6f} cannot reserve {estimate_usd:.6f} for {operation}"
                )
            self._held += estimate_usd
            self._entries.append(LedgerEntry(operation, estimate_usd, None, "reserved"))
            return Reservation(self, len(self._entries) - 1)

    def _commit(
        self, index: int, actual_usd: float, cost_basis: str, billed_usd: float | None = None
    ) -> None:
        if billed_usd is not None and (not math.isfinite(billed_usd) or billed_usd < 0):
            raise ValueError("Invalid billed cost")
        if not math.isfinite(actual_usd) or actual_usd < 0:
            raise ValueError("actual spend must be finite and nonnegative")
        with self._lock:
            old = self._entries[index]
            if old.state != "reserved":
                raise RuntimeError("only a reserved entry can be committed")
            self._held = max(0.0, self._held - old.estimate_usd)
            self._spent += actual_usd
            self._entries[index] = replace(
                old,
                actual_usd=actual_usd,
                state="committed",
                cost_basis=cost_basis,
                billed_usd=billed_usd,
            )
            if self.cap_usd is not None and actual_usd > old.estimate_usd:
                self._stopped = True
                raise SpendLimitReached(
                    f"reported USD {actual_usd:.6f} exceeds reservation {old.estimate_usd:.6f}"
                )

    def _release(self, index: int) -> None:
        with self._lock:
            old = self._entries[index]
            if old.state != "reserved":
                raise RuntimeError("only a reserved entry can be released")
            self._held = max(0.0, self._held - old.estimate_usd)
            self._entries[index] = replace(old, state="released", cost_basis="unknown")

    def report(self) -> dict[str, Any]:
        with self._lock:
            entries = list(self._entries)
            spent, held = self._spent, self._held
            unpriced = sorted(self._unpriced_models)
        charges = [e for e in entries if e.state == "committed"]
        known = [e.billed_usd for e in charges if e.billed_usd is not None]
        return {
            "cap_usd": self.cap_usd,
            "spent_usd": round(spent, 9),
            "reserved_usd": round(held, 9),
            "estimated_usage_usd": round(
                sum(e.actual_usd or 0 for e in charges if e.cost_basis == "estimated_usage"), 9
            ),
            "unknown_bound_usd": round(
                sum(e.actual_usd or 0 for e in charges if e.cost_basis == "unknown_bound"), 9
            ),
            "billed_usd": sum(known) if len(known) == len(charges) else None,
            "cap_breached_usd": round(
                max(0.0, spent - self.cap_usd) if self.cap_usd is not None else 0.0, 9
            ),
            "entries": [asdict(e) for e in entries],
            "unpriced_models": unpriced,
        }

    def event(self, operation: str, state: str) -> None:
        """Record a zero-cost cache, retry or refusal event for the audit trail."""
        with self._lock:
            self._entries.append(LedgerEntry(operation, 0.0, 0.0, state, "none"))

    def unpriced_model(self, model: str) -> None:
        with self._lock:
            self._unpriced_models.add(model)
            self._entries.append(LedgerEntry(f"model:{model}", 0.0, None, "unpriced", "unknown"))

    def persist(self, directory: Path, *, outcome: str) -> None:
        """Write summary and append-friendly events even after a failure."""
        report = {**self.report(), "outcome": outcome}
        write_json(directory / "spend.json", report)
        write_jsonl(directory / "spend.jsonl", report["entries"])


_CURRENT: ContextVar[SpendLedger | None] = ContextVar("hel_spend_ledger", default=None)


@contextmanager
def use_ledger(ledger: SpendLedger | None) -> Iterator[None]:
    token = _CURRENT.set(ledger)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def active_ledger() -> SpendLedger | None:
    return _CURRENT.get()


@contextmanager
def ledger_scope(
    cap_usd: float | None, directory: Path | None = None, *, record_refusals: bool = False
) -> Iterator[SpendLedger]:
    """Publish a ledger to nested calls and persist it in a finally block."""
    ledger = SpendLedger(cap_usd, record_refusals=record_refusals)
    outcome = "completed"
    try:
        with use_ledger(ledger):
            yield ledger
    except SpendLimitReached:
        outcome = "incomplete"
        raise
    except Exception:
        outcome = "error"
        raise
    finally:
        if directory is not None:
            ledger.persist(directory, outcome=outcome)


def estimate_model_call(request: dict[str, Any], prices: dict[str, tuple[float, float]]) -> float:
    """Conservative declared cost from input bytes, framing and ``max_tokens``."""
    model = str(request["model"])
    if model not in prices:
        raise SpendLimitReached(f"model {model!r} has no price for a bounded run")
    # One token per UTF-8 byte is deliberately much more conservative than a
    # tokenizer heuristic. The fixed margin covers provider framing and tool schema
    # serialization that is absent from the request object.
    input_tokens = len(json.dumps(request, sort_keys=True, default=str).encode()) + 512
    output_tokens = int(request.get("max_tokens", 0))
    if output_tokens < 0:
        raise ValueError("max_tokens cannot be negative")
    price_in, price_out = prices[model]
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


@contextmanager
def reserve_model_call(
    operation: str, request: dict[str, Any], prices: dict[str, tuple[float, float]]
) -> Iterator[Reservation | None]:
    ledger = active_ledger()
    if ledger is None:
        yield None
        return
    try:
        estimate = estimate_model_call(request, prices)
    except SpendLimitReached:
        ledger.unpriced_model(str(request.get("model")))
        raise
    with reserve_declared(operation, estimate) as reservation:
        yield reservation


@contextmanager
def reserve_declared(operation: str, estimate_usd: float) -> Iterator[Reservation | None]:
    """Reserve a declared bound and record the full bound if the call fails."""
    ledger = active_ledger()
    reservation = ledger.reserve(operation, estimate_usd) if ledger else None
    try:
        yield reservation
    finally:
        if reservation is not None:
            reservation.charge_unknown_bound()
