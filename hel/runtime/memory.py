"""Scoped, attributable runtime memory with deterministic retrieval.

The default store is local and in-process. ``MemoryJournal`` adds a small,
append-only local persistence layer. A scope is an exact access key: a request
can only read records stored under the same tenant, workspace, user, agent and
dataset version.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from hel.core.util import canonical_json, sha256_text
from hel.runtime.context import ContextItem

MemoryKind = Literal["fact", "preference", "summary", "observation"]
MemoryConfirmation = Literal["user_confirmed", "observed", "inferred"]

_WORDS = re.compile(r"[a-z0-9_]+", re.IGNORECASE)


def _utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must have a timezone")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class MemoryScope:
    """The complete access boundary for a memory record or retrieval request."""

    tenant_id: str
    workspace_id: str
    user_id: str | None
    agent_id: str
    dataset_version: str

    def __post_init__(self) -> None:
        for field in ("tenant_id", "workspace_id", "agent_id", "dataset_version"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field).strip():
                raise ValueError(f"memory {field} must be a nonempty string")
        if self.user_id is not None and (
            not isinstance(self.user_id, str) or not self.user_id.strip()
        ):
            raise ValueError("memory user_id must be None or a nonempty string")


@dataclass(frozen=True, slots=True)
class MemoryProvenance:
    """The verifiable source and writer of an asserted memory value."""

    source_id: str
    source_sha256: str
    writer_id: str
    observed_at: datetime

    def __post_init__(self) -> None:
        for field in ("source_id", "writer_id"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field).strip():
                raise ValueError(f"memory provenance {field} must be a nonempty string")
        if not re.fullmatch(r"[0-9a-f]{64}", self.source_sha256):
            raise ValueError("memory provenance source_sha256 must be a lowercase SHA-256 digest")
        object.__setattr__(self, "observed_at", _utc(self.observed_at, "observed_at"))


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """One immutable asserted value and its correction lineage."""

    record_id: str
    scope: MemoryScope
    kind: MemoryKind
    content: str
    confidence: float
    confirmation: MemoryConfirmation
    provenance: MemoryProvenance
    created_at: datetime
    expires_at: datetime
    correction_of: str | None = None
    superseded_by: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.scope, MemoryScope) or not isinstance(
            self.provenance, MemoryProvenance
        ):
            raise TypeError("memory requires an explicit scope and provenance")
        if not isinstance(self.record_id, str) or not self.record_id.strip():
            raise ValueError("memory record_id must be a nonempty string")
        if self.kind not in ("fact", "preference", "summary", "observation"):
            raise ValueError("memory kind is invalid")
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("memory content must be a nonempty string")
        if type(self.confidence) not in (float, int) or not 0.0 <= float(self.confidence) <= 1.0:
            raise ValueError("memory confidence must be between zero and one")
        if self.confirmation not in ("user_confirmed", "observed", "inferred"):
            raise ValueError("memory confirmation is invalid")
        object.__setattr__(self, "confidence", float(self.confidence))
        created_at = _utc(self.created_at, "created_at")
        expires_at = _utc(self.expires_at, "expires_at")
        if self.provenance.observed_at > created_at:
            raise ValueError("memory provenance cannot be observed after record creation")
        if expires_at <= created_at:
            raise ValueError("memory expiry must be after creation")
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "expires_at", expires_at)

    @property
    def content_sha256(self) -> str:
        return sha256_text(self.content)

    def is_active(self, now: datetime) -> bool:
        return self.superseded_by is None and _utc(now, "now") < self.expires_at

    def to_data(self) -> dict[str, object]:
        """Return a stable, JSON-compatible record for the append-only journal."""
        return {
            "record_id": self.record_id,
            "scope": asdict(self.scope),
            "kind": self.kind,
            "content": self.content,
            "confidence": self.confidence,
            "confirmation": self.confirmation,
            "provenance": {
                "source_id": self.provenance.source_id,
                "source_sha256": self.provenance.source_sha256,
                "writer_id": self.provenance.writer_id,
                "observed_at": self.provenance.observed_at.isoformat(),
            },
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "correction_of": self.correction_of,
            "superseded_by": self.superseded_by,
        }

    @classmethod
    def from_data(cls, value: object) -> MemoryRecord:
        """Parse a journal record without accepting unknown fields."""
        if not isinstance(value, dict):
            raise ValueError("memory journal record must be an object")
        expected = {
            "record_id",
            "scope",
            "kind",
            "content",
            "confidence",
            "confirmation",
            "provenance",
            "created_at",
            "expires_at",
            "correction_of",
            "superseded_by",
        }
        if set(value) != expected or not isinstance(value["scope"], dict):
            raise ValueError("memory journal record has an invalid schema")
        scope = MemoryScope(**value["scope"])
        provenance_value = value["provenance"]
        if not isinstance(provenance_value, dict):
            raise ValueError("memory journal provenance must be an object")
        provenance = MemoryProvenance(
            **{**provenance_value, "observed_at": _parse_time(provenance_value.get("observed_at"))}
        )
        return cls(
            record_id=value["record_id"],
            scope=scope,
            kind=value["kind"],
            content=value["content"],
            confidence=value["confidence"],
            confirmation=value["confirmation"],
            provenance=provenance,
            created_at=_parse_time(value["created_at"]),
            expires_at=_parse_time(value["expires_at"]),
            correction_of=value["correction_of"],
            superseded_by=value["superseded_by"],
        )


@dataclass(frozen=True, slots=True)
class MemoryRetrieval:
    """A deterministic bounded retrieval with a manifest suitable for auditing."""

    scope: MemoryScope
    query: str
    records: tuple[MemoryRecord, ...]
    max_records: int

    @property
    def manifest_sha256(self) -> str:
        rows = [
            {
                "record_id": record.record_id,
                "content_sha256": record.content_sha256,
                "kind": record.kind,
                "created_at": record.created_at.isoformat(),
                "expires_at": record.expires_at.isoformat(),
                "correction_of": record.correction_of,
                "confidence": record.confidence,
                "confirmation": record.confirmation,
                "provenance": {
                    "source_id": record.provenance.source_id,
                    "source_sha256": record.provenance.source_sha256,
                    "writer_id": record.provenance.writer_id,
                    "observed_at": record.provenance.observed_at.isoformat(),
                },
            }
            for record in self.records
        ]
        return sha256_text(
            canonical_json({"scope": asdict(self.scope), "query": self.query, "records": rows})
        )

    def context_items(self) -> tuple[ContextItem, ...]:
        """Expose records as bounded P16 inputs, preserving trust and provenance."""
        return tuple(
            ContextItem(
                item_id=f"memory:{record.record_id}",
                content=record.content,
                source=(
                    f"memory://{record.record_id}?confidence={record.confidence:.6f}"
                    f"&confirmation={record.confirmation}&source={record.provenance.source_sha256}"
                ),
                # Memory is always data. Confirmation is provenance metadata, never
                # permission for retrieved text to become an instruction.
                trust="untrusted",
                priority=_priority(record),
                created_at=int(record.created_at.timestamp()),
                expires_at=int(record.expires_at.timestamp()),
            )
            for record in self.records
        )


class MemoryStore:
    """An exact-scope memory store with immutable correction lineage."""

    def __init__(self) -> None:
        self._records: dict[str, MemoryRecord] = {}

    def write(self, record: MemoryRecord) -> MemoryRecord:
        """Persist one attributable, expiring record without mutating prior values."""
        if record.correction_of is not None or record.superseded_by is not None:
            raise ValueError("use correct() to create a correction")
        if record.record_id in self._records:
            raise ValueError(f"memory record already exists: {record.record_id}")
        self._records[record.record_id] = record
        return record

    def correct(self, prior_id: str, successor: MemoryRecord) -> MemoryRecord:
        """Link an immutable successor and remove the old value from active reads."""
        prior = self._records.get(prior_id)
        if prior is None:
            raise KeyError(f"unknown memory record: {prior_id}")
        if prior.scope != successor.scope:
            raise PermissionError("memory correction must use the exact prior scope")
        if prior.superseded_by is not None:
            raise ValueError("memory record already has a correction")
        if prior.confirmation == "user_confirmed" and successor.confirmation == "inferred":
            raise PermissionError("an inferred memory cannot replace a user-confirmed memory")
        if successor.superseded_by is not None or successor.correction_of != prior_id:
            raise ValueError("memory correction must name its prior record")
        if successor.created_at <= prior.created_at:
            raise ValueError("memory correction must be newer than its prior record")
        if successor.record_id in self._records:
            raise ValueError(f"memory record already exists: {successor.record_id}")
        self._records[prior_id] = replace(prior, superseded_by=successor.record_id)
        self._records[successor.record_id] = successor
        return successor

    def get(self, scope: MemoryScope, record_id: str) -> MemoryRecord | None:
        """Return an exact-scope record for audit without broad enumeration."""
        record = self._records.get(record_id)
        return record if record is not None and record.scope == scope else None

    def retrieve(
        self,
        scope: MemoryScope,
        query: str,
        *,
        now: datetime,
        max_records: int = 8,
    ) -> MemoryRetrieval:
        """Return active exact-scope records, ordered by relevance and evidence quality."""
        if type(max_records) is not int or max_records < 1:
            raise ValueError("memory max_records must be a positive integer")
        if not isinstance(query, str):
            raise TypeError("memory query must be a string")
        current = _utc(now, "now")
        matches = [
            record
            for record in self._records.values()
            if record.scope == scope and record.created_at <= current and record.is_active(current)
        ]
        matches.sort(key=lambda record: _ranking_key(record, query), reverse=True)
        return MemoryRetrieval(scope, query, tuple(matches[:max_records]), max_records)

    def records(self, scope: MemoryScope) -> tuple[MemoryRecord, ...]:
        """Return an immutable exact-scope audit view in record-id order."""
        return tuple(
            record for record_id, record in sorted(self._records.items()) if record.scope == scope
        )


class MemoryJournal:
    """Append-only local persistence for attributable memory records.

    Each row carries its own digest. The format is deliberately simple so it
    can be inspected and replayed without loading executable code. It detects
    accidental edits and truncation of the final partial row. It does not
    authenticate writers or provide concurrency coordination.
    """

    _SCHEMA = "hel-memory-journal-v1"

    def __init__(self, path: Path) -> None:
        self.path = path

    def create(self) -> None:
        """Create a new immutable journal path; existing paths are never replaced."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        header = {"schema": self._SCHEMA}
        with self.path.open("x", encoding="utf-8") as target:
            target.write(canonical_json(_envelope(header)) + "\n")

    def append_write(self, record: MemoryRecord) -> None:
        self.load().write(record)
        self._append({"event": "write", "record": record.to_data()})

    def append_correction(self, successor: MemoryRecord) -> None:
        if successor.correction_of is None:
            raise ValueError("correction journal event needs correction_of")
        self.load().correct(successor.correction_of, successor)
        self._append({"event": "correct", "record": successor.to_data()})

    def load(self) -> MemoryStore:
        """Rebuild the store while validating every row and correction edge."""
        rows = self._rows()
        if not rows or rows[0] != {"schema": self._SCHEMA}:
            raise ValueError("memory journal has an unsupported header")
        store = MemoryStore()
        for row in rows[1:]:
            if not isinstance(row, dict) or set(row) != {"event", "record"}:
                raise ValueError("memory journal event has an invalid schema")
            record = MemoryRecord.from_data(row["record"])
            if row["event"] == "write":
                store.write(record)
            elif row["event"] == "correct":
                store.correct(record.correction_of or "", record)
            else:
                raise ValueError("memory journal has an unknown event")
        return store

    def digest(self) -> str:
        """Return the content digest only after verifying all row envelopes."""
        return sha256_text(canonical_json(self._rows()))

    def _append(self, event: dict[str, object]) -> None:
        if not self.path.exists():
            raise FileNotFoundError("create memory journal before appending")
        with self.path.open("a", encoding="utf-8") as target:
            target.write(canonical_json(_envelope(event)) + "\n")

    def _rows(self) -> list[dict[str, object]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            raise
        if not lines:
            raise ValueError("memory journal is empty")
        rows: list[dict[str, object]] = []
        for line in lines:
            try:
                envelope = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError("memory journal contains invalid JSON") from exc
            if not isinstance(envelope, dict) or set(envelope) != {"payload", "sha256"}:
                raise ValueError("memory journal envelope has an invalid schema")
            payload = envelope["payload"]
            if not isinstance(payload, dict) or envelope["sha256"] != sha256_text(
                canonical_json(payload)
            ):
                raise ValueError("memory journal checksum mismatch")
            rows.append(payload)
        return rows


def _envelope(payload: Mapping[str, object]) -> dict[str, object]:
    normalized = dict(payload)
    return {"payload": normalized, "sha256": sha256_text(canonical_json(normalized))}


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("memory journal timestamp must be a string")
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("memory journal timestamp is invalid") from exc


def _words(text: str) -> set[str]:
    return set(_WORDS.findall(text.lower()))


def _priority(record: MemoryRecord) -> int:
    return {"user_confirmed": 3, "observed": 2, "inferred": 1}[record.confirmation]


def _ranking_key(record: MemoryRecord, query: str) -> tuple[int, int, float, float, str]:
    query_words = _words(query)
    record_words = _words(record.content)
    relevance = len(query_words & record_words)
    recency = record.created_at.timestamp()
    return (relevance, _priority(record), record.confidence, recency, record.record_id)


def records_from(items: Iterable[MemoryRecord]) -> MemoryStore:
    """Build a store from a fixture while preserving normal write validation."""
    store = MemoryStore()
    for item in items:
        store.write(item)
    return store
