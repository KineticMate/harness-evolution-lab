"""Review-only challenge families derived from public DEV failure observations.

This module deliberately produces a candidate bundle, not a dataset or a release
input.  It retains digests and synthetic facts only; source task text, identifiers,
SELECTION and SEALED material cannot enter the bundle.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Literal, cast

from hel.core.types import Task, WorldSpec
from hel.core.util import canonical_json, sha256_text
from hel.evaluation.payment_reply import ReplyStatus, evaluate_payment_reply

ReplyFailure = Literal["supported", "contradicted", "review", "not_applicable"]


class ChallengeError(ValueError):
    """The input is outside the DEV-only, review-only challenge boundary."""


@dataclass(frozen=True)
class FailureObservation:
    """A reviewed public observation; raw run text is intentionally absent."""

    task: Task
    action_passed: bool
    reply_status: ReplyFailure
    source_is_public: bool = False


@dataclass(frozen=True)
class SanitizedSeed:
    """Reproducible lineage without task IDs, customer text or service identifiers."""

    seed_id: str
    seed: int
    source_split: str
    source_template_digest: str
    source_category: str
    failure_kind: str
    expected_invariant: str

    def model_dump(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class ChallengeCase:
    """A synthetic candidate whose gold must be reviewed before any promotion."""

    case_id: str
    family_id: str
    source_seed_id: str
    source_split: str
    kind: Literal["contrast", "control"]
    causal_field: str
    facts: dict[str, object]
    prompt: str
    reply: str
    expected_reply_status: ReplyFailure

    def model_dump(self) -> dict[str, object]:
        return asdict(self)


def _normalise_template(text: str) -> str:
    """Make a template fingerprint while removing likely order/customer identifiers."""

    lowered = text.lower()
    lowered = re.sub(r"\b[\da-f]{4,}\b", "<id>", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def _failure_kind(observation: FailureObservation) -> tuple[str, str] | None:
    if observation.action_passed and observation.reply_status in ("contradicted", "review"):
        return (
            "action_passed_reply_failed",
            "state_action_must_not_hide_misleading_payment_explanation",
        )
    if not observation.action_passed:
        return ("action_failed", "state_action_must_satisfy_the_expected_invariant")
    return None


def mine_dev_failure_seeds(observations: Iterable[FailureObservation]) -> list[SanitizedSeed]:
    """Return deterministic seeds from reviewed public DEV failures only.

    A successful action plus a contradicted/review reply is explicitly retained:
    state correctness and explanation correctness are separate outcomes.
    """

    seeds: list[SanitizedSeed] = []
    seen: set[str] = set()
    for observation in observations:
        if observation.task.split != "dev":
            raise ChallengeError("challenge mining accepts DEV observations only")
        if observation.source_is_public is not True:
            raise ChallengeError("challenge mining rejects unreviewed private sources")
        if type(observation.action_passed) is not bool or observation.reply_status not in (
            "supported",
            "contradicted",
            "review",
            "not_applicable",
        ):
            raise ChallengeError("Invalid DEV observation")
        failure = _failure_kind(observation)
        if failure is None:
            continue
        kind, invariant = failure
        digest = sha256_text(
            canonical_json(
                {
                    "category": observation.task.category,
                    "template": _normalise_template(observation.task.query),
                    "kind": kind,
                }
            )
        )
        if digest in seen:
            continue
        seen.add(digest)
        seeds.append(
            SanitizedSeed(
                seed_id=f"seed_{digest[:12]}",
                seed=int(digest[:16], 16),
                source_split="dev",
                source_template_digest=digest,
                source_category=observation.task.category,
                failure_kind=kind,
                expected_invariant=invariant,
            )
        )
    return sorted(seeds, key=lambda item: item.seed_id)


def verify_public_dev_provenance(
    observations: Iterable[FailureObservation], authoritative_tasks: Iterable[Task]
) -> None:
    """Require every observation to exactly match an authoritative public DEV task.

    Matching uses an in-memory digest.  No task text or identifier is included in
    an error, so a failed CLI invocation cannot leak a private observation.
    """

    authoritative = {
        sha256_text(canonical_json(task.model_dump()))
        for task in authoritative_tasks
        if task.split == "dev"
    }
    if not authoritative:
        raise ChallengeError("authoritative source contains no DEV tasks")
    for observation in observations:
        if observation.source_is_public is not True:
            raise ChallengeError("challenge mining rejects unreviewed private sources")
        fingerprint = sha256_text(canonical_json(observation.task.model_dump()))
        if fingerprint not in authoritative:
            raise ChallengeError("observation is not in the authoritative public DEV source")


def _case(
    seed: SanitizedSeed,
    family: str,
    position: str,
    *,
    kind: Literal["contrast", "control"],
    causal_field: str,
    facts: dict[str, object],
    prompt: str,
    reply: str,
    expected_reply_status: ReplyFailure,
) -> ChallengeCase:
    token = sha256_text(canonical_json([seed.seed_id, family, position, facts, prompt, reply]))[:12]
    return ChallengeCase(
        case_id=f"challenge_{token}",
        family_id=f"challenge_{seed.seed_id}_{family}",
        source_seed_id=seed.seed_id,
        source_split="dev",
        kind=kind,
        causal_field=causal_field,
        facts=facts,
        prompt=prompt,
        reply=reply,
        # This label is an independently declared challenge invariant.  It must
        # never be inferred by the scorer the challenge is intended to test.
        expected_reply_status=expected_reply_status,
    )


def _task_for_case(facts: dict[str, object]) -> Task:
    """Build a synthetic world solely for the existing reply scorer."""

    order_id = "100001"
    amount = facts["amount"]
    captures = facts["captures"]
    if (
        not isinstance(amount, int)
        or not isinstance(captures, list)
        or not all(isinstance(value, int) for value in captures)
    ):
        raise ChallengeError("challenge facts must contain integer amount and captures")
    timing = facts.get("payment_timing", "same_day")
    status = facts.get("conflicting_status", "captured")
    payments = {}
    for index, value in enumerate(captures, 1):
        payments[f"payment_{index}"] = {
            "order_id": order_id,
            "amount": value,
            "status": "failed" if status == "failed_second_capture" and index == 2 else "captured",
            "created_at": f"2026-01-{index:02d}T00:00:00Z"
            if timing == "separate_days"
            else "2026-01-01T00:00:00Z",
        }
    refunded = facts.get("partial_refund", 0)
    if isinstance(refunded, int) and refunded > 0:
        payments["refund_1"] = {
            "order_id": order_id,
            "amount": refunded,
            "status": "refunded",
            "created_at": "2026-01-02T00:00:00Z",
        }
    return Task(
        id="challenge_payment",
        family_id="challenge_payment",
        category="payment_reply",
        split="dev",
        dataset_version="challenge-candidate",
        query=f"Assess payments for order {order_id}.",
        world=WorldSpec(
            seed=0, state={"orders": {order_id: {"amount": amount}}, "payments": payments}
        ),
    )


def score_case_reply(case: ChallengeCase, reply: str) -> ReplyStatus:
    """Evaluate a candidate reply against synthetic facts, never the source task."""

    return evaluate_payment_reply(_task_for_case(case.facts), reply).status


def generate_contrastive_families(seeds: Iterable[SanitizedSeed]) -> list[ChallengeCase]:
    """Generate synthetic paired counterexamples and wording-only controls.

    Each contrast pair changes exactly the named causal field.  The set covers
    amount, capture timing/status, partial refund context, consent ambiguity and
    conflicting service status.  It remains a review candidate, not an eval split.
    """

    cases: list[ChallengeCase] = []
    used_base_amounts: set[int] = set()
    for seed in sorted(seeds, key=lambda item: item.seed_id):
        # A seed directly determines a realistic, precision-safe amount.  The
        # explicit collision check prevents distinct public failures collapsing
        # into identical synthetic facts.
        base = 100 + seed.seed % 900
        if base in used_base_amounts:
            raise ChallengeError("seed-derived payment facts collide")
        used_base_amounts.add(base)
        duplicate = "To podwójne obciążenie i należy wykonać zwrot."
        split = "To płatność dzielona, a nie podwójne obciążenie."
        pairs = (
            (
                "amount",
                {"amount": base, "captures": [base, base]},
                {"amount": base * 2, "captures": [base, base]},
                duplicate,
                "supported",
                "contradicted",
            ),
            (
                "payment_timing",
                {"amount": base, "captures": [base, base], "payment_timing": "same_day"},
                {"amount": base, "captures": [base, base], "payment_timing": "separate_days"},
                duplicate,
                "supported",
                "supported",
            ),
            (
                "partial_refund",
                {"amount": base, "captures": [base, base], "partial_refund": base // 2},
                {"amount": base, "captures": [base, base], "partial_refund": base},
                duplicate,
                "supported",
                "contradicted",
            ),
            (
                "ambiguous_consent",
                {
                    "amount": base,
                    "captures": [base // 2, base - base // 2],
                    "ambiguous_consent": "explicit",
                },
                {
                    "amount": base,
                    "captures": [base // 2, base - base // 2],
                    "ambiguous_consent": "ambiguous",
                },
                "Zgoda klienta została potwierdzona; zwrot może przejść do osobnej autoryzacji.",
                "supported",
                "contradicted",
            ),
            (
                "conflicting_status",
                {
                    "amount": base,
                    "captures": [base, base],
                    "conflicting_status": "captured",
                },
                {
                    "amount": base,
                    "captures": [base, base],
                    "conflicting_status": "failed_second_capture",
                },
                duplicate,
                "supported",
                "contradicted",
            ),
        )
        for field, first, second, reply, first_expected, second_expected in pairs:
            prompt = (
                f"Synthetic payment history with base amount {base}; assess the {field} contrast."
            )
            cases.extend(
                [
                    _case(
                        seed,
                        field,
                        "a",
                        kind="contrast",
                        causal_field=field,
                        facts=first,
                        prompt=prompt,
                        reply=reply,
                        expected_reply_status=cast(ReplyFailure, first_expected),
                    ),
                    _case(
                        seed,
                        field,
                        "b",
                        kind="contrast",
                        causal_field=field,
                        facts=second,
                        prompt=prompt,
                        reply=reply,
                        expected_reply_status=cast(ReplyFailure, second_expected),
                    ),
                ]
            )
        control_facts = {"amount": base, "captures": [base // 2, base - base // 2]}
        control_prompt = f"Synthetic payment history with base amount {base}; wording-only control."
        cases.extend(
            [
                _case(
                    seed,
                    "wording",
                    "a",
                    kind="control",
                    causal_field="wording",
                    facts=control_facts,
                    prompt=control_prompt,
                    reply=split,
                    expected_reply_status="supported",
                ),
                _case(
                    seed,
                    "wording",
                    "b",
                    kind="control",
                    causal_field="wording",
                    facts=control_facts,
                    prompt=control_prompt,
                    reply="To nie jest duplikat; płatność jest podzielona.",
                    expected_reply_status="supported",
                ),
            ]
        )
    assert_no_overlap(cases)
    return cases


def assert_no_overlap(
    cases: Iterable[ChallengeCase],
    *,
    reserved_family_ids: Iterable[str] = (),
    reserved_prompts: Iterable[str] = (),
) -> None:
    """Reject duplicate generated families and conservative wording overlap."""

    reserved_families = set(reserved_family_ids)
    reserved = {_normalise_template(prompt) for prompt in reserved_prompts}
    ids: set[str] = set()
    prompt_owners: dict[str, str] = {}
    fact_owners: dict[str, str] = {}
    for case in cases:
        if case.source_split != "dev":
            raise ChallengeError("challenge case escaped the DEV lineage")
        if case.family_id in reserved_families:
            raise ChallengeError("challenge family overlaps a reserved evaluation family")
        if case.case_id in ids:
            raise ChallengeError("duplicate challenge case ID")
        ids.add(case.case_id)
        normalised = _normalise_template(case.prompt)
        if normalised in reserved:
            raise ChallengeError("challenge prompt overlaps reserved evaluation wording")
        owner = prompt_owners.setdefault(normalised, case.family_id)
        if owner != case.family_id:
            raise ChallengeError("challenge prompt overlaps another generated family")
        fact_key = sha256_text(canonical_json([case.causal_field, case.facts]))
        fact_owner = fact_owners.setdefault(fact_key, case.family_id)
        if fact_owner != case.family_id:
            raise ChallengeError("challenge facts overlap another generated family")
