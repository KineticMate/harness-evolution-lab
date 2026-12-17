"""Read-only work proposals and a scoped append-only review queue.

This module can describe work that needs a human decision.  It has no tool
executor, network client, or callback field.  A queue event is an audit record,
not permission to execute the proposed work.
"""

from __future__ import annotations

import builtins
import fcntl
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TextIO

from hel.core.util import canonical_json, sha256_text
from hel.runtime.memory import MemoryScope

ProposalStatus = Literal["active", "approved", "rejected", "expired"]
ReviewDecision = Literal["approve", "reject"]


def _utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must have a timezone")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class WorkSignal:
    """One read-only observation, never an executable request."""

    signal_id: str
    scope: MemoryScope
    kind: str
    subject: str
    evidence_uri: str
    evidence_sha256: str
    observed_at: datetime
    expires_at: datetime
    confidence: float
    impact: int

    def __post_init__(self) -> None:
        for field in ("signal_id", "kind", "subject", "evidence_uri"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"signal {field} must be a nonempty string")
        if not isinstance(self.scope, MemoryScope):
            raise TypeError("signal scope must be MemoryScope")
        if len(self.evidence_sha256) != 64 or any(
            value not in "0123456789abcdef" for value in self.evidence_sha256
        ):
            raise ValueError("signal evidence_sha256 must be a lowercase SHA-256 digest")
        if type(self.confidence) not in (int, float) or not 0 <= self.confidence <= 1:
            raise ValueError("signal confidence must be between zero and one")
        if type(self.impact) is not int or self.impact < 0 or self.impact > 100:
            raise ValueError("signal impact must be an integer from zero through 100")
        observed = _utc(self.observed_at, "observed_at")
        expires = _utc(self.expires_at, "expires_at")
        if expires <= observed:
            raise ValueError("signal expires_at must be after observed_at")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "expires_at", expires)
        object.__setattr__(self, "confidence", float(self.confidence))

    def active(self, now: datetime) -> bool:
        instant = _utc(now, "now")
        return self.observed_at <= instant < self.expires_at

    def to_data(self) -> dict[str, object]:
        data = asdict(self)
        data["observed_at"] = self.observed_at.isoformat()
        data["expires_at"] = self.expires_at.isoformat()
        return data

    @classmethod
    def from_data(cls, value: object) -> WorkSignal:
        if not isinstance(value, dict):
            raise ValueError("signal must be an object")
        required = {
            "signal_id",
            "scope",
            "kind",
            "subject",
            "evidence_uri",
            "evidence_sha256",
            "observed_at",
            "expires_at",
            "confidence",
            "impact",
        }
        if set(value) != required or not isinstance(value["scope"], dict):
            raise ValueError("signal has an invalid schema")
        return cls(
            signal_id=value["signal_id"],
            scope=MemoryScope(**value["scope"]),
            kind=value["kind"],
            subject=value["subject"],
            evidence_uri=value["evidence_uri"],
            evidence_sha256=value["evidence_sha256"],
            observed_at=datetime.fromisoformat(value["observed_at"]),
            expires_at=datetime.fromisoformat(value["expires_at"]),
            confidence=value["confidence"],
            impact=value["impact"],
        )


@dataclass(frozen=True, slots=True)
class ProposalPolicy:
    """A reviewed rule that maps one allowed signal kind to a work proposal."""

    rule_id: str
    signal_kind: str
    title: str
    required_capabilities: frozenset[str]
    owner: str
    min_confidence: float
    min_impact: int

    def __post_init__(self) -> None:
        for field in ("rule_id", "signal_kind", "title", "owner"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field).strip():
                raise ValueError(f"proposal policy {field} must be a nonempty string")
        if not self.required_capabilities or any(
            not item.strip() for item in self.required_capabilities
        ):
            raise ValueError("proposal policy needs capabilities")
        if type(self.min_confidence) not in (int, float) or not 0 <= self.min_confidence <= 1:
            raise ValueError("proposal policy min_confidence must be between zero and one")
        if type(self.min_impact) is not int or not 0 <= self.min_impact <= 100:
            raise ValueError("proposal policy min_impact must be from zero through 100")
        object.__setattr__(self, "min_confidence", float(self.min_confidence))


@dataclass(frozen=True, slots=True)
class WorkProposal:
    """A human-reviewable request. Its status cannot authorize execution."""

    proposal_id: str
    work_key: str
    scope: MemoryScope
    title: str
    policy_rule: str
    evidence: tuple[WorkSignal, ...]
    confidence: float
    impact: int
    required_capabilities: frozenset[str]
    owner: str
    expires_at: datetime
    status: ProposalStatus = "active"
    review_reason: str | None = None

    def __post_init__(self) -> None:
        if self.status not in ("active", "approved", "rejected", "expired"):
            raise ValueError("proposal has an invalid status")
        if not self.proposal_id or not self.work_key or not self.title or not self.policy_rule:
            raise ValueError("proposal identity and policy fields must be nonempty")
        if not self.evidence or any(signal.scope != self.scope for signal in self.evidence):
            raise ValueError("proposal evidence must be nonempty and share its exact scope")
        if type(self.confidence) not in (int, float) or not 0 <= self.confidence <= 1:
            raise ValueError("proposal confidence must be between zero and one")
        if type(self.impact) is not int or not 0 <= self.impact <= 100:
            raise ValueError("proposal impact must be from zero through 100")
        expires = _utc(self.expires_at, "expires_at")
        if any(signal.expires_at > expires for signal in self.evidence):
            raise ValueError("proposal may not outlive its evidence")
        object.__setattr__(self, "expires_at", expires)
        object.__setattr__(self, "confidence", float(self.confidence))

    @property
    def priority(self) -> float:
        return round(self.confidence * self.impact, 6)

    def active(self, now: datetime) -> bool:
        return self.status == "active" and _utc(now, "now") < self.expires_at

    def to_data(self) -> dict[str, object]:
        return {
            "proposal_id": self.proposal_id,
            "work_key": self.work_key,
            "scope": asdict(self.scope),
            "title": self.title,
            "policy_rule": self.policy_rule,
            "evidence": [signal.to_data() for signal in self.evidence],
            "confidence": self.confidence,
            "impact": self.impact,
            "required_capabilities": sorted(self.required_capabilities),
            "owner": self.owner,
            "expires_at": self.expires_at.isoformat(),
            "status": self.status,
            "review_reason": self.review_reason,
        }

    @classmethod
    def from_data(cls, value: object) -> WorkProposal:
        if not isinstance(value, dict):
            raise ValueError("proposal must be an object")
        required = {
            "proposal_id",
            "work_key",
            "scope",
            "title",
            "policy_rule",
            "evidence",
            "confidence",
            "impact",
            "required_capabilities",
            "owner",
            "expires_at",
            "status",
            "review_reason",
        }
        if (
            set(value) != required
            or not isinstance(value["scope"], dict)
            or not isinstance(value["evidence"], list)
        ):
            raise ValueError("proposal has an invalid schema")
        return cls(
            proposal_id=value["proposal_id"],
            work_key=value["work_key"],
            scope=MemoryScope(**value["scope"]),
            title=value["title"],
            policy_rule=value["policy_rule"],
            evidence=tuple(WorkSignal.from_data(item) for item in value["evidence"]),
            confidence=value["confidence"],
            impact=value["impact"],
            required_capabilities=frozenset(value["required_capabilities"]),
            owner=value["owner"],
            expires_at=datetime.fromisoformat(value["expires_at"]),
            status=value["status"],
            review_reason=value["review_reason"],
        )


class ProposalEngine:
    """Evaluate reviewed policies over allowed read-only signals."""

    def __init__(self, policies: Iterable[ProposalPolicy]) -> None:
        configured = tuple(policies)
        self._policies = {policy.signal_kind: policy for policy in configured}
        if len(self._policies) != len(configured):
            raise ValueError("one policy per signal kind is required")

    def propose(self, signals: Iterable[WorkSignal], *, now: datetime) -> tuple[WorkProposal, ...]:
        eligible: dict[tuple[MemoryScope, str], list[tuple[ProposalPolicy, WorkSignal]]] = {}
        for signal in signals:
            if not isinstance(signal, WorkSignal):
                raise TypeError("proposal engine accepts WorkSignal values only")
            policy = self._policies.get(signal.kind)
            if policy is None or not signal.active(now):
                continue
            if signal.confidence < policy.min_confidence or signal.impact < policy.min_impact:
                continue
            eligible.setdefault((signal.scope, signal.subject), []).append((policy, signal))
        proposals: list[WorkProposal] = []
        for (scope, subject), candidates in eligible.items():
            # Different reviewed rules describing the same subject are a conflict.
            # Do not let a local ranking decide which business interpretation wins.
            if len({policy.rule_id for policy, _ in candidates}) != 1:
                continue
            rule = candidates[0][0].rule_id
            evidence = [signal for _, signal in candidates]
            evidence = sorted(evidence, key=lambda item: (item.signal_id, item.evidence_sha256))
            policy = self._policies[evidence[0].kind]
            # Signal identifiers are delivery metadata.  Evidence hashes decide whether
            # a terminal decision can be reopened.
            evidence_digest = sha256_text(
                canonical_json(sorted({item.evidence_sha256 for item in evidence}))
            )
            work_key = sha256_text(
                canonical_json({"scope": asdict(scope), "rule": rule, "subject": subject})
            )
            proposals.append(
                WorkProposal(
                    proposal_id=sha256_text(work_key + evidence_digest),
                    work_key=work_key,
                    scope=scope,
                    title=policy.title,
                    policy_rule=policy.rule_id,
                    evidence=tuple(evidence),
                    confidence=min(item.confidence for item in evidence),
                    impact=max(item.impact for item in evidence),
                    required_capabilities=policy.required_capabilities,
                    owner=policy.owner,
                    expires_at=min(item.expires_at for item in evidence),
                )
            )
        return tuple(sorted(proposals, key=lambda item: (-item.priority, item.proposal_id)))


class ProposalQueue:
    """A file-locked append-only queue. Queue events never execute proposals."""

    _SCHEMA = "hel-proposal-queue-v1"

    def __init__(self, path: Path) -> None:
        self.path = path

    def create(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("x", encoding="utf-8") as target:
            payload = {"schema": self._SCHEMA}
            target.write(
                canonical_json({"payload": payload, "sha256": sha256_text(canonical_json(payload))})
                + "\n"
            )

    def offer(self, proposal: WorkProposal, *, now: datetime) -> WorkProposal:
        """Store a proposal or attach genuinely new evidence to the active one."""
        if not isinstance(proposal, WorkProposal):
            raise TypeError("queue accepts WorkProposal values only")
        self._validate_offer(proposal, now=now)
        with self._locked() as target:
            rows = self._rows_locked(target)
            state = self._load_rows(rows)
            current = state.get(proposal.work_key)
            seen = self._seen_hashes(rows, proposal.work_key)
            fresh = {signal.evidence_sha256 for signal in proposal.evidence} - seen
            if current is not None:
                if current.status == "active" and not current.active(now):
                    current = replace(current, status="expired", review_reason="expired")
                    self._write(target, {"event": "expire", "proposal": current.to_data()})
                if current.status == "approved":
                    return current
                if current.status == "active":
                    if not fresh:
                        return current
                    merged = self._merge(current, proposal)
                    if merged != current:
                        self._write(target, {"event": "evidence", "proposal": merged.to_data()})
                    return merged
                if current.status in ("rejected", "expired") and not fresh:
                    return current
            self._write(target, {"event": "offer", "proposal": proposal.to_data()})
            return proposal

    def decide(
        self,
        scope: MemoryScope,
        proposal_id: str,
        decision: ReviewDecision,
        *,
        reviewer: str,
        reason: str,
        now: datetime,
    ) -> WorkProposal:
        if decision not in ("approve", "reject") or not reviewer.strip() or not reason.strip():
            raise ValueError("review decision, reviewer and reason are required")
        with self._locked() as target:
            state = self._load_locked(target)
            proposal = next(
                (item for item in state.values() if item.proposal_id == proposal_id), None
            )
            if proposal is None or proposal.scope != scope:
                raise PermissionError("proposal is unavailable in this scope")
            if not proposal.active(now):
                if proposal.status == "active":
                    proposal = replace(proposal, status="expired", review_reason="expired")
                    self._write(target, {"event": "expire", "proposal": proposal.to_data()})
                return proposal
            status: ProposalStatus = "approved" if decision == "approve" else "rejected"
            updated = replace(proposal, status=status, review_reason=f"{reviewer}: {reason}")
            self._write(target, {"event": "review", "proposal": updated.to_data()})
            return updated

    def list(self, scope: MemoryScope, *, now: datetime) -> tuple[WorkProposal, ...]:
        with self._locked() as target:
            state = self._load_locked(target)
            result: builtins.list[WorkProposal] = []
            for proposal in state.values():
                if proposal.scope != scope:
                    continue
                if proposal.status == "active" and not proposal.active(now):
                    proposal = replace(proposal, status="expired", review_reason="expired")
                    self._write(target, {"event": "expire", "proposal": proposal.to_data()})
                    state[proposal.work_key] = proposal
                result.append(proposal)
            return tuple(sorted(result, key=lambda item: (-item.priority, item.proposal_id)))

    def audit(self, scope: MemoryScope) -> tuple[dict[str, object], ...]:
        with self._locked() as target:
            return tuple(row for row in self._rows_locked(target) if self._row_scope(row) == scope)

    def _merge(self, current: WorkProposal, offered: WorkProposal) -> WorkProposal:
        if current.scope != offered.scope or current.work_key != offered.work_key:
            raise ValueError("queue cannot merge unrelated proposals")
        # A new delivery ID for bytes already reviewed is not fresh evidence.
        signals = {signal.evidence_sha256: signal for signal in current.evidence}
        for signal in offered.evidence:
            signals.setdefault(signal.evidence_sha256, signal)
        evidence = tuple(
            sorted(signals.values(), key=lambda item: (item.signal_id, item.evidence_sha256))
        )
        if evidence == current.evidence:
            return current
        digest = sha256_text(canonical_json(sorted(signal.evidence_sha256 for signal in evidence)))
        return replace(
            current,
            proposal_id=sha256_text(current.work_key + digest),
            evidence=evidence,
            confidence=min(signal.confidence for signal in evidence),
            impact=max(signal.impact for signal in evidence),
            expires_at=min(signal.expires_at for signal in evidence),
        )

    def _locked(self) -> _LockedFile:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return _LockedFile(self.path)

    def _load_locked(self, target: _LockedFile) -> dict[str, WorkProposal]:
        rows = self._rows_locked(target)
        return self._load_rows(rows)

    def _load_rows(self, rows: builtins.list[dict[str, object]]) -> dict[str, WorkProposal]:
        if not rows or rows[0] != {"schema": self._SCHEMA}:
            raise ValueError("proposal queue has an unsupported header")
        state: dict[str, WorkProposal] = {}
        for row in rows[1:]:
            if row.get("event") not in ("offer", "evidence", "review", "expire"):
                raise ValueError("proposal queue has an invalid event")
            proposal = WorkProposal.from_data(row.get("proposal"))
            state[proposal.work_key] = proposal
        return state

    @staticmethod
    def _seen_hashes(rows: builtins.list[dict[str, object]], work_key: str) -> set[str]:
        seen: set[str] = set()
        for row in rows[1:]:
            proposal_data = row.get("proposal")
            if not isinstance(proposal_data, dict) or proposal_data.get("work_key") != work_key:
                continue
            proposal = WorkProposal.from_data(proposal_data)
            seen.update(signal.evidence_sha256 for signal in proposal.evidence)
        return seen

    @staticmethod
    def _validate_offer(proposal: WorkProposal, *, now: datetime) -> None:
        if proposal.status != "active" or proposal.review_reason is not None:
            raise ValueError("only an unreviewed active proposal can be offered")
        if not proposal.active(now):
            raise ValueError("cannot offer an expired or future proposal")
        subjects = {signal.subject for signal in proposal.evidence}
        if len(subjects) != 1:
            raise ValueError("proposal evidence must have one subject")
        expected_key = sha256_text(
            canonical_json(
                {
                    "scope": asdict(proposal.scope),
                    "rule": proposal.policy_rule,
                    "subject": next(iter(subjects)),
                }
            )
        )
        expected_id = sha256_text(
            expected_key
            + sha256_text(
                canonical_json(sorted({signal.evidence_sha256 for signal in proposal.evidence}))
            )
        )
        if proposal.work_key != expected_key or proposal.proposal_id != expected_id:
            raise ValueError("proposal identity is not derived from its scoped evidence")

    def _rows_locked(self, target: _LockedFile) -> builtins.list[dict[str, object]]:
        target.file.seek(0)
        rows: builtins.list[dict[str, object]] = []
        for line in target.file:
            envelope = json.loads(line)
            if not isinstance(envelope, dict) or set(envelope) != {"payload", "sha256"}:
                raise ValueError("proposal queue has an invalid envelope")
            payload = envelope["payload"]
            if not isinstance(payload, dict) or envelope["sha256"] != sha256_text(
                canonical_json(payload)
            ):
                raise ValueError("proposal queue checksum mismatch")
            rows.append(payload)
        return rows

    def _write(self, target: _LockedFile, payload: dict[str, object]) -> None:
        target.file.seek(0, 2)
        target.file.write(
            canonical_json({"payload": payload, "sha256": sha256_text(canonical_json(payload))})
            + "\n"
        )
        target.file.flush()

    @staticmethod
    def _row_scope(row: Mapping[str, object]) -> MemoryScope | None:
        proposal = row.get("proposal")
        if not isinstance(proposal, dict) or not isinstance(proposal.get("scope"), dict):
            return None
        return MemoryScope(**proposal["scope"])


class _LockedFile:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.file: TextIO

    def __enter__(self) -> _LockedFile:
        self.file = self.path.open("a+", encoding="utf-8")
        fcntl.flock(self.file.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        self.file.close()
