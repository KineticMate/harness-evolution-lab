"""Read-only proposal and queue contract tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from hel.core.util import sha256_text
from hel.runtime.memory import MemoryScope
from hel.runtime.proposals import ProposalEngine, ProposalPolicy, ProposalQueue, WorkSignal

NOW = datetime(2026, 12, 17, tzinfo=UTC)
SCOPE = MemoryScope("tenant", "workspace", "user", "agent", "v1")
OTHER = MemoryScope("tenant", "other", "user", "agent", "v1")
POLICY = ProposalPolicy(
    "reconcile-ticket",
    "handoff.reconciliation_required",
    "Reconcile support ticket",
    frozenset({"get_order", "create_ticket"}),
    "support-owner",
    0.8,
    40,
)


def signal(
    identifier: str = "run-1",
    *,
    scope: MemoryScope = SCOPE,
    confidence: float = 0.9,
    impact: int = 80,
    expires: datetime | None = None,
) -> WorkSignal:
    evidence = f"trace://{identifier}"
    return WorkSignal(
        identifier,
        scope,
        "handoff.reconciliation_required",
        "order:1001",
        evidence,
        sha256_text(evidence),
        NOW,
        expires or NOW + timedelta(hours=1),
        confidence,
        impact,
    )


def test_allowlisted_signal_proposes_without_an_executor() -> None:
    proposal = ProposalEngine((POLICY,)).propose((signal(),), now=NOW)[0]
    assert proposal.policy_rule == "reconcile-ticket"
    assert proposal.required_capabilities == frozenset({"get_order", "create_ticket"})
    assert proposal.status == "active"
    assert not hasattr(ProposalEngine, "execute")


def test_low_confidence_expired_and_unknown_signals_do_not_propose() -> None:
    engine = ProposalEngine((POLICY,))
    assert engine.propose((signal(confidence=0.79),), now=NOW) == ()
    assert (
        engine.propose(
            (signal(expires=NOW + timedelta(seconds=1)),), now=NOW + timedelta(seconds=1)
        )
        == ()
    )
    unknown = WorkSignal(
        "unknown",
        SCOPE,
        "unreviewed",
        "x",
        "fixture://x",
        sha256_text("x"),
        NOW,
        NOW + timedelta(hours=1),
        1.0,
        100,
    )
    assert engine.propose((unknown,), now=NOW) == ()
    future = WorkSignal(
        "future",
        SCOPE,
        POLICY.signal_kind,
        "x",
        "fixture://future",
        sha256_text("future"),
        NOW + timedelta(minutes=1),
        NOW + timedelta(hours=1),
        1.0,
        100,
    )
    assert engine.propose((future,), now=NOW) == ()


def test_conflicting_reviewed_rules_for_one_subject_do_not_propose() -> None:
    other_policy = ProposalPolicy(
        "close-ticket",
        "handoff.close_required",
        "Close ticket",
        frozenset({"get_order"}),
        "support-owner",
        0.8,
        40,
    )
    conflicting = WorkSignal(
        "close",
        SCOPE,
        "handoff.close_required",
        "order:1001",
        "fixture://close",
        sha256_text("close"),
        NOW,
        NOW + timedelta(hours=1),
        0.9,
        80,
    )
    assert ProposalEngine((POLICY, other_policy)).propose((signal(), conflicting), now=NOW) == ()


def test_queue_deduplicates_concurrent_offers_and_links_evidence(tmp_path) -> None:
    queue = ProposalQueue(tmp_path / "queue.jsonl")
    queue.create()
    engine = ProposalEngine((POLICY,))
    first, second = (
        engine.propose((signal("a"),), now=NOW)[0],
        engine.propose((signal("b"),), now=NOW)[0],
    )
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda value: queue.offer(value, now=NOW),
                (first, second, first, second, first, second, first, second),
            )
        )
    active = queue.list(SCOPE, now=NOW)
    assert len(active) == 1
    assert {item.signal_id for item in active[0].evidence} == {"a", "b"}
    assert len({item.work_key for item in results}) == 1
    assert len(queue.audit(SCOPE)) >= 2
    retransmitted = WorkSignal(
        "new-id-same-bytes",
        SCOPE,
        POLICY.signal_kind,
        "order:1001",
        active[0].evidence[0].evidence_uri,
        active[0].evidence[0].evidence_sha256,
        NOW,
        NOW + timedelta(hours=1),
        0.9,
        80,
    )
    same = ProposalEngine((POLICY,)).propose((retransmitted,), now=NOW)[0]
    assert queue.offer(same, now=NOW) == active[0]


def test_scope_review_expiry_and_rejection_need_new_evidence(tmp_path) -> None:
    queue = ProposalQueue(tmp_path / "queue.jsonl")
    queue.create()
    proposal = ProposalEngine((POLICY,)).propose((signal(),), now=NOW)[0]
    active = queue.offer(proposal, now=NOW)
    with pytest.raises(PermissionError):
        queue.decide(
            OTHER, active.proposal_id, "reject", reviewer="reviewer", reason="wrong", now=NOW
        )
    rejected = queue.decide(
        SCOPE, active.proposal_id, "reject", reviewer="reviewer", reason="unsafe", now=NOW
    )
    assert rejected.status == "rejected"
    assert queue.offer(proposal, now=NOW).status == "rejected"
    retransmitted = ProposalEngine((POLICY,)).propose(
        (
            WorkSignal(
                "same-bytes-new-id",
                SCOPE,
                POLICY.signal_kind,
                "order:1001",
                proposal.evidence[0].evidence_uri,
                proposal.evidence[0].evidence_sha256,
                NOW,
                NOW + timedelta(hours=1),
                0.9,
                80,
            ),
        ),
        now=NOW,
    )[0]
    assert queue.offer(retransmitted, now=NOW).status == "rejected"
    fresh = ProposalEngine((POLICY,)).propose((signal("new"),), now=NOW)[0]
    assert queue.offer(fresh, now=NOW).status == "active"
    expired = queue.list(SCOPE, now=NOW + timedelta(hours=2))
    assert any(item.status == "expired" for item in expired)


def test_terminal_history_expiry_and_approval_do_not_reopen(tmp_path) -> None:
    queue = ProposalQueue(tmp_path / "queue.jsonl")
    queue.create()
    engine = ProposalEngine((POLICY,))
    first = engine.propose((signal("first"),), now=NOW)[0]
    second = engine.propose((signal("second"),), now=NOW)[0]
    merged = queue.offer(first, now=NOW)
    merged = queue.offer(second, now=NOW)
    rejected = queue.decide(
        SCOPE, merged.proposal_id, "reject", reviewer="reviewer", reason="unsafe", now=NOW
    )
    assert rejected.status == "rejected"
    assert queue.offer(first, now=NOW).status == "rejected"

    later = NOW + timedelta(hours=2)
    fresh_signal = WorkSignal(
        "fresh",
        SCOPE,
        POLICY.signal_kind,
        "order:1001",
        "trace://fresh",
        sha256_text("trace://fresh"),
        later,
        later + timedelta(hours=1),
        0.9,
        80,
    )
    fresh = engine.propose((fresh_signal,), now=later)[0]
    assert queue.offer(fresh, now=later).status == "active"
    # Historical evidence is not fresh after the queue has reopened for new evidence.
    replay_first = WorkSignal(
        "replay-first",
        SCOPE,
        POLICY.signal_kind,
        "order:1001",
        first.evidence[0].evidence_uri,
        first.evidence[0].evidence_sha256,
        later,
        later + timedelta(hours=1),
        0.9,
        80,
    )
    assert (
        queue.offer(engine.propose((replay_first,), now=later)[0], now=later).proposal_id
        == fresh.proposal_id
    )
    approved = queue.decide(
        SCOPE, fresh.proposal_id, "approve", reviewer="reviewer", reason="checked", now=later
    )
    replay_second = replace(
        replay_first,
        signal_id="replay-second",
        evidence_uri=second.evidence[0].evidence_uri,
        evidence_sha256=second.evidence[0].evidence_sha256,
    )
    assert (
        queue.offer(engine.propose((replay_second,), now=later)[0], now=later).status == "approved"
    )
    assert approved.status == "approved"


def test_offer_requires_active_scope_derived_identity(tmp_path) -> None:
    queue = ProposalQueue(tmp_path / "queue.jsonl")
    queue.create()
    proposal = ProposalEngine((POLICY,)).propose((signal(),), now=NOW)[0]
    with pytest.raises(ValueError, match="identity"):
        queue.offer(replace(proposal, work_key="forged"), now=NOW)
    with pytest.raises(ValueError, match="expired"):
        queue.offer(proposal, now=NOW + timedelta(hours=2))


def test_fresh_offer_expires_stale_active_record_before_reopening(tmp_path) -> None:
    queue = ProposalQueue(tmp_path / "queue.jsonl")
    queue.create()
    engine = ProposalEngine((POLICY,))
    queue.offer(engine.propose((signal("stale"),), now=NOW)[0], now=NOW)
    later = NOW + timedelta(hours=2)
    fresh_signal = WorkSignal(
        "fresh-after-expiry",
        SCOPE,
        POLICY.signal_kind,
        "order:1001",
        "trace://fresh-after-expiry",
        sha256_text("trace://fresh-after-expiry"),
        later,
        later + timedelta(hours=1),
        0.9,
        80,
    )
    reopened = queue.offer(engine.propose((fresh_signal,), now=later)[0], now=later)
    assert reopened.status == "active"
    assert any(event.get("event") == "expire" for event in queue.audit(SCOPE))


def test_tampered_queue_and_unknown_review_are_rejected(tmp_path) -> None:
    queue = ProposalQueue(tmp_path / "queue.jsonl")
    queue.create()
    proposal = ProposalEngine((POLICY,)).propose((signal(),), now=NOW)[0]
    queue.offer(proposal, now=NOW)
    with pytest.raises(PermissionError):
        queue.decide(SCOPE, "missing", "approve", reviewer="reviewer", reason="ok", now=NOW)
    queue.path.write_text(queue.path.read_text().replace("reconcile-ticket", "tampered"))
    with pytest.raises(ValueError, match="checksum"):
        queue.list(SCOPE, now=NOW)
