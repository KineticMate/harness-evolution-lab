"""Durable, fail-closed spend accounting for a live-model campaign.

``SpendLedger`` is deliberately in-memory and scoped to one invocation.  A
campaign has a different failure mode: a process may die after the provider
has accepted a request but before it writes a receipt.  This module stores the
reservation before the request can start and charges an unresolved reservation
at its full bound when the database is opened again.
"""

from __future__ import annotations

import math
import os
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from threading import RLock
from typing import Any

from hel.control.spend import SpendLimitReached
from hel.core.util import canonical_json, sha256_text


class CampaignError(RuntimeError):
    """The campaign audit trail cannot perform the requested transition."""


class Campaign:
    """A SQLite-backed budget shared safely by independent processes.

    Reservations are durable before the provider call.  A fresh process marks
    all unresolved reservations as ``unknown`` at their reserved amount.  This
    intentionally prefers a conservative bill over accidentally exceeding a
    campaign cap after a crash.
    """

    def __init__(self, path: Path, cap_usd: float) -> None:
        if not math.isfinite(cap_usd) or cap_usd <= 0:
            raise ValueError("USD cap must be a positive finite number")
        self._lock = RLock()
        self.path = Path(path)
        self.cap_usd = float(cap_usd)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, closing(self._connection()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._create_schema(connection)
                stored_cap = self._meta(connection, "cap_usd")
                if stored_cap is None:
                    self._set_meta(connection, "cap_usd", repr(self.cap_usd))
                    self._set_meta(connection, "stopped", "0")
                elif not math.isclose(float(stored_cap), self.cap_usd, rel_tol=0.0, abs_tol=1e-12):
                    raise ValueError(
                        "campaign already exists with a different cap; "
                        "refusing to reinterpret history"
                    )
                self._recover_unresolved(connection)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def reserve(self, request_id: str, amount_usd: float) -> None:
        """Durably hold ``amount_usd`` for a unique request before sending it."""
        self._validate_request_id(request_id)
        amount = self._validate_amount(amount_usd, "reservation")
        with self._transaction() as connection:
            if connection.execute(
                "SELECT 1 FROM campaign_entries WHERE request_id = ?", (request_id,)
            ).fetchone():
                raise CampaignError(f"duplicate campaign request_id: {request_id}")
            if (
                self._stopped(connection)
                or self._admitted_total(connection) + amount > self.cap_usd + 1e-12
            ):
                self._set_meta(connection, "stopped", "1")
                raise SpendLimitReached(
                    f"USD cap {self.cap_usd:.6f} cannot reserve {amount:.6f} for {request_id}"
                )
            connection.execute(
                "INSERT INTO campaign_entries("
                "request_id, reserved_usd, actual_usd, state, receipt_json, owner_pid) "
                "VALUES (?, ?, NULL, 'reserved', NULL, ?)",
                (request_id, amount, os.getpid()),
            )

    def commit(self, request_id: str, actual_usd: float, receipt: dict[str, Any]) -> None:
        """Reconcile a reservation from a verified provider receipt.

        An overage is recorded, then the campaign is permanently stopped.  The
        caller still receives ``SpendLimitReached`` so it cannot make another
        provider call under a cap that has already been exceeded.
        """
        self._validate_request_id(request_id)
        actual = self._validate_amount(actual_usd, "actual spend")
        if not isinstance(receipt, Mapping):
            raise ValueError("receipt must be a mapping")
        try:
            receipt_json = canonical_json(dict(receipt))
        except (TypeError, ValueError) as error:
            raise ValueError("receipt must be JSON serializable") from error

        exceeded = False
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT reserved_usd, state FROM campaign_entries WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise CampaignError(f"unknown campaign request_id: {request_id}")
            if row[1] != "reserved":
                raise CampaignError(f"request_id is already {row[1]}: {request_id}")
            reserved = float(row[0])
            connection.execute(
                "UPDATE campaign_entries SET actual_usd = ?, state = 'committed', receipt_json = ? "
                "WHERE request_id = ?",
                (actual, receipt_json, request_id),
            )
            exceeded = (
                actual > reserved + 1e-12 or self._spent_total(connection) > self.cap_usd + 1e-12
            )
            if exceeded:
                self._set_meta(connection, "stopped", "1")
        if exceeded:
            raise SpendLimitReached(
                f"reported USD {actual:.6f} exceeds campaign reservation or cap for {request_id}"
            )

    def unknown(self, request_id: str) -> None:
        """Charge an unresolved request at its reserved bound (idempotently)."""
        self._validate_request_id(request_id)
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT reserved_usd, state FROM campaign_entries WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise CampaignError(f"unknown campaign request_id: {request_id}")
            if row[1] == "unknown":
                return
            if row[1] != "reserved":
                raise CampaignError(f"request_id is already {row[1]}: {request_id}")
            connection.execute(
                "UPDATE campaign_entries SET actual_usd = reserved_usd, "
                "state = 'unknown' WHERE request_id = ?",
                (request_id,),
            )
            self._set_meta(connection, "stopped", "1")

    def report(self) -> dict[str, Any]:
        """Return an auditable summary without exposing provider receipt data."""
        with self._lock, closing(self._connection()) as connection:
            rows = connection.execute(
                "SELECT request_id, reserved_usd, actual_usd, state, receipt_json "
                "FROM campaign_entries ORDER BY request_id"
            ).fetchall()
            spent = sum(
                float(row[2]) for row in rows if row[3] != "reserved" and row[2] is not None
            )
            reserved = sum(float(row[1]) for row in rows if row[3] == "reserved")
            unknown = sum(
                float(row[2]) for row in rows if row[3] == "unknown" and row[2] is not None
            )
            return {
                "cap_usd": self.cap_usd,
                "spent_usd": round(spent, 9),
                "reserved_usd": round(reserved, 9),
                "unknown_bound_usd": round(unknown, 9),
                "cap_breached_usd": round(max(0.0, spent - self.cap_usd), 9),
                "stopped": self._stopped(connection),
                "entries": [
                    {
                        "request_id": row[0],
                        "reserved_usd": row[1],
                        "actual_usd": row[2],
                        "state": row[3],
                        "receipt_sha256": sha256_text(row[4]) if row[4] is not None else None,
                    }
                    for row in rows
                ],
            }

    def _connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=30.0, isolation_level=None)
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock, closing(self._connection()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()

    @staticmethod
    def _create_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS campaign_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS campaign_entries ("
            "request_id TEXT PRIMARY KEY, reserved_usd REAL NOT NULL, actual_usd REAL, "
            "state TEXT NOT NULL CHECK(state IN ('reserved', 'committed', 'unknown')), "
            "receipt_json TEXT, "
            "owner_pid INTEGER)"
        )
        columns = {row[1] for row in connection.execute("PRAGMA table_info(campaign_entries)")}
        if "owner_pid" not in columns:
            connection.execute("ALTER TABLE campaign_entries ADD COLUMN owner_pid INTEGER")

    @staticmethod
    def _meta(connection: sqlite3.Connection, key: str) -> str | None:
        row = connection.execute("SELECT value FROM campaign_meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    @staticmethod
    def _set_meta(connection: sqlite3.Connection, key: str, value: str) -> None:
        connection.execute(
            "INSERT INTO campaign_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _recover_unresolved(self, connection: sqlite3.Connection) -> None:
        # A concurrent process is allowed to open the campaign for reporting or
        # its own request.  Its still-live reservation remains a hold; only a
        # dead owner is a crash/restart ambiguity that must be charged.
        rows = connection.execute(
            "SELECT request_id, owner_pid FROM campaign_entries WHERE state = 'reserved'"
        ).fetchall()
        abandoned = [row[0] for row in rows if not self._pid_is_alive(row[1])]
        if abandoned:
            connection.executemany(
                "UPDATE campaign_entries SET actual_usd = reserved_usd, "
                "state = 'unknown' WHERE request_id = ?",
                [(request_id,) for request_id in abandoned],
            )
            self._set_meta(connection, "stopped", "1")

    @staticmethod
    def _validate_request_id(request_id: str) -> None:
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be a non-empty string")

    @staticmethod
    def _validate_amount(amount: float, label: str) -> float:
        if not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount < 0:
            raise ValueError(f"{label} must be finite and nonnegative")
        return float(amount)

    @staticmethod
    def _spent_total(connection: sqlite3.Connection) -> float:
        row = connection.execute(
            "SELECT COALESCE(SUM(actual_usd), 0) FROM campaign_entries "
            "WHERE state IN ('committed', 'unknown')"
        ).fetchone()
        return float(row[0])

    def _admitted_total(self, connection: sqlite3.Connection) -> float:
        row = connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN state = 'reserved' THEN "
            "reserved_usd ELSE actual_usd END), 0) "
            "FROM campaign_entries"
        ).fetchone()
        return float(row[0])

    def _stopped(self, connection: sqlite3.Connection) -> bool:
        return self._meta(connection, "stopped") == "1"

    @staticmethod
    def _pid_is_alive(pid: object) -> bool:
        if not isinstance(pid, int) or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            # We cannot prove that the owner died, so preserve the hold.
            return True
        return True
