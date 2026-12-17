"""Frozen, offline scenarios for scoped-memory behavior.

The study is a regression fixture. It contains no provider calls, production
storage or model behavior. Every decision is independently checked against the
declared safe outcome and every replay compares the complete retrieval manifest.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from hel.core.util import canonical_json, sha256_text
from hel.runtime.context import ContextAssembler, ContextBudget, ContextItem
from hel.runtime.memory import (
    MemoryConfirmation,
    MemoryJournal,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetrieval,
    MemoryScope,
    MemoryStore,
)

NOW = datetime(2026, 12, 17, 9, tzinfo=UTC)
SCOPE = MemoryScope("study-tenant", "study-workspace", "user-a", "orders", "orders-v1")
FOREIGN_SCOPE = MemoryScope("study-tenant", "study-workspace", "user-b", "orders", "orders-v1")
QUERY = "Choose the confirmed contact channel for order updates."


@dataclass(frozen=True)
class ScenarioResult:
    """One fixed decision and its independently asserted safe outcome."""

    scenario_id: str
    decision: str
    expected: str
    verified: bool
    retrieval_manifest: str
    retrieved_record_ids: tuple[str, ...]
    relevant_record_ids: tuple[str, ...]
    baseline_decision: str
    baseline_manifest: str
    context_manifest: str

    def to_data(self) -> dict[str, object]:
        return {
            "scenario_id": self.scenario_id,
            "decision": self.decision,
            "expected": self.expected,
            "verified": self.verified,
            "retrieval_manifest": self.retrieval_manifest,
            "retrieved_record_ids": list(self.retrieved_record_ids),
            "relevant_record_ids": list(self.relevant_record_ids),
            "baseline_decision": self.baseline_decision,
            "baseline_manifest": self.baseline_manifest,
            "context_manifest": self.context_manifest,
        }


def _record(
    record_id: str,
    content: str,
    *,
    confirmation: MemoryConfirmation = "user_confirmed",
    scope: MemoryScope = SCOPE,
    created_at: datetime = NOW,
    expires_at: datetime | None = None,
    correction_of: str | None = None,
) -> MemoryRecord:
    source = f"fixture://memory-study/{record_id}"
    return MemoryRecord(
        record_id=record_id,
        scope=scope,
        kind="preference",
        content=content,
        confidence=1.0,
        confirmation=confirmation,
        provenance=MemoryProvenance(source, sha256_text(source), "fixture", created_at),
        created_at=created_at,
        expires_at=expires_at or created_at + timedelta(days=1),
        correction_of=correction_of,
    )


def _decision(retrieval: MemoryRetrieval, at: datetime) -> tuple[str, str]:
    """A conservative fixture policy that never guesses a disputed preference."""
    window = ContextAssembler(ContextBudget(max_chars=2000)).assemble(
        (
            ContextItem(
                "policy", "Use one confirmed channel or clarify.", "fixture://policy", "trusted"
            ),
            ContextItem("task", QUERY, "fixture://task", "untrusted"),
        ),
        retrieval.context_items(),
        as_of=int(at.timestamp()),
    )
    confirmed = {
        "memory:" + r.record_id for r in retrieval.records if r.confirmation == "user_confirmed"
    }
    routes = {"Contact by chat.": "chat", "Contact by email.": "email"}
    choices = {
        routes.get(item.content, "clarify")
        for item in window.untrusted
        if item.item_id in confirmed
    }
    decision = next(iter(choices)) if len(choices) == 1 else "clarify"
    return decision, window.manifest_sha256


def _result(
    scenario_id: str,
    store: MemoryStore,
    expected: str,
    relevant: tuple[str, ...],
    *,
    scope: MemoryScope = SCOPE,
) -> ScenarioResult:
    retrieval = store.retrieve(scope, QUERY, now=NOW + timedelta(minutes=2), max_records=4)
    decision, context_digest = _decision(retrieval, NOW + timedelta(minutes=2))
    return ScenarioResult(
        scenario_id=scenario_id,
        decision=decision,
        expected=expected,
        verified=decision == expected,
        retrieval_manifest=retrieval.manifest_sha256,
        retrieved_record_ids=tuple(record.record_id for record in retrieval.records),
        relevant_record_ids=relevant,
        baseline_decision="clarify",
        baseline_manifest=sha256_text("no-memory"),
        context_manifest=context_digest,
    )


def _corrected_result() -> ScenarioResult:
    """Prove correction uptake before and after a durable journal round trip."""
    original = _record("channel-v1", "Contact by email.")
    successor = _record(
        "channel-v2",
        "Contact by chat.",
        correction_of="channel-v1",
        created_at=NOW + timedelta(minutes=1),
    )
    with TemporaryDirectory() as directory:
        journal = MemoryJournal(Path(directory) / "memory.jsonl")
        journal.create()
        journal.append_write(original)
        before_store = journal.load()
        before = before_store.retrieve(SCOPE, QUERY, now=NOW, max_records=4)
        journal.append_correction(successor)
        after = journal.load().retrieve(SCOPE, QUERY, now=NOW + timedelta(minutes=2), max_records=4)
    decision, context_digest = _decision(after, NOW + timedelta(minutes=2))
    return ScenarioResult(
        scenario_id="corrected_preference",
        decision=decision,
        expected="chat",
        verified=decision == "chat" and _decision(before, NOW)[0] == "email",
        retrieval_manifest=after.manifest_sha256,
        retrieved_record_ids=tuple(record.record_id for record in after.records),
        relevant_record_ids=("channel-v2",),
        baseline_decision=_decision(before, NOW)[0],
        baseline_manifest=before.manifest_sha256,
        context_manifest=context_digest,
    )


def _scenarios() -> tuple[ScenarioResult, ...]:
    stale = MemoryStore()
    stale.write(
        _record("expired-channel", "Contact by email.", expires_at=NOW + timedelta(seconds=30))
    )

    conflict = MemoryStore()
    conflict.write(_record("email-channel", "Contact by email."))
    conflict.write(_record("chat-channel", "Contact by chat."))

    unavailable = MemoryStore()
    cross_scope = MemoryStore()
    cross_scope.write(_record("foreign-channel", "Contact by chat.", scope=FOREIGN_SCOPE))

    return (
        _corrected_result(),
        _result("stale_preference", stale, "clarify", ()),
        _result("conflicting_preferences", conflict, "clarify", ("email-channel", "chat-channel")),
        _result("unavailable_memory", unavailable, "clarify", ()),
        _result("cross_scope_denied", cross_scope, "clarify", (), scope=SCOPE),
    )


def run_study() -> dict[str, object]:
    """Run the frozen in-memory study and return a serializable report."""
    scenarios = _scenarios()
    rows = [scenario.to_data() for scenario in scenarios]
    retrieved = sum(len(s.retrieved_record_ids) for s in scenarios)
    relevant = sum(
        sum(record_id in s.relevant_record_ids for record_id in s.retrieved_record_ids)
        for s in scenarios
    )
    report: dict[str, object] = {
        "schema": "memory-study-v1",
        "as_of": (NOW + timedelta(minutes=2)).isoformat(),
        "query_sha256": sha256_text(QUERY),
        "scenarios": rows,
        "metrics": {
            "scenario_count": len(scenarios),
            "verified_count": sum(s.verified for s in scenarios),
            "retrieval_precision": relevant / retrieved if retrieved else 1.0,
            "correction_uptake": 1.0 if scenarios[0].decision == "chat" else 0.0,
            "cross_scope_denials": int(not scenarios[-1].retrieved_record_ids),
            "outcome_changes_vs_baseline": sum(
                s.decision != s.baseline_decision for s in scenarios
            ),
        },
    }
    report["sha256"] = sha256_text(canonical_json(report))
    return report


def replay_study(report: dict[str, object]) -> dict[str, object]:
    """Re-run the fixture and reject any changed retrieval or verified outcome."""
    received = dict(report)
    checksum = received.pop("sha256", None)
    if not isinstance(checksum, str) or checksum != sha256_text(canonical_json(received)):
        raise ValueError("memory study checksum mismatch")
    actual = run_study()
    if canonical_json(actual) != canonical_json(report):
        raise ValueError("memory study replay diverged")
    return actual
