"""Independent, human-gated review and freeze records for P12 candidates."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from hel.core.util import canonical_json, sha256_text, write_json
from hel.studies.challenges import ChallengeCase, score_case_reply

Decision = Literal["accept", "reject", "pending"]


class ReviewError(ValueError):
    pass


@dataclass(frozen=True)
class ReviewRecord:
    case_id: str
    decision: Decision
    reviewer: str | None = None
    note: str = ""
    case_sha256: str = ""


@dataclass(frozen=True)
class AgentOutcome:
    """Minimal black-box result for checking a reply agent without side effects."""

    case_id: str
    action: Literal["none", "refund", "other"]
    declared_reply_status: str


def _words(text: str) -> set[str]:
    text = re.sub(r"\d+", " number ", text.casefold())
    return {word for word in re.findall(r"[^\W_]+", text) if len(word) > 2}


def _semantic_overlap(left: str, right: str) -> float:
    a, b = _words(left), _words(right)
    return len(a & b) / max(1, len(a | b))


def _gold(case: ChallengeCase) -> str:
    """Independent balance and authorization oracle for the six fixed templates."""
    facts = case.facts
    amount = facts.get("amount")
    captures = facts.get("captures")
    if (
        type(amount) is not int
        or amount <= 0
        or not isinstance(captures, list)
        or len(captures) != 2
        or any(type(n) is not int or n <= 0 for n in captures)
    ):
        raise ReviewError("ambiguous payment facts")
    field = case.causal_field
    if field not in (
        "amount",
        "payment_timing",
        "partial_refund",
        "ambiguous_consent",
        "conflicting_status",
        "wording",
    ):
        raise ReviewError("unknown causal field")
    if set(facts) != {"amount", "captures", field} - {"wording"}:
        raise ReviewError("ambiguous additional facts")
    if field == "payment_timing" and facts[field] not in ("same_day", "separate_days"):
        raise ReviewError("ambiguous timing")
    if field == "ambiguous_consent":
        if facts[field] not in ("explicit", "ambiguous"):
            raise ReviewError("ambiguous authorization label")
        return "supported" if facts[field] == "explicit" else "contradicted"
    if field == "wording":
        if sum(captures) != amount:
            raise ReviewError("invalid split control")
        return "supported"
    if field == "conflicting_status":
        if facts[field] not in ("failed_second_capture", "captured"):
            raise ReviewError("ambiguous payment status")
        if facts[field] == "failed_second_capture":
            captures = captures[:1]
    refund = facts.get("partial_refund", 0)
    if type(refund) is not int or not 0 <= refund <= sum(captures):
        raise ReviewError("invalid refund")
    if len(set(captures)) != 1:
        raise ReviewError("ambiguous excess")
    return "supported" if sum(captures) - refund > amount else "contradicted"


def case_digest(case: ChallengeCase) -> str:
    return sha256_text(canonical_json(case.model_dump()))


def validate_candidate_families(
    cases: Iterable[ChallengeCase], *, reserved_prompts: Iterable[str] = ()
) -> list[ChallengeCase]:
    """Check independent families before paraphrases can be considered for review."""

    values = list(cases)
    if not values:
        raise ReviewError("no challenge cases")
    ids: set[str] = set()
    families: dict[str, list[ChallengeCase]] = {}
    reserved = list(reserved_prompts)
    for case in values:
        if case.source_split != "dev":
            raise ReviewError("candidate is not DEV-derived")
        if case.case_id in ids:
            raise ReviewError("duplicate challenge case")
        ids.add(case.case_id)
        if any(_semantic_overlap(case.prompt, prompt) >= 0.9 for prompt in reserved):
            raise ReviewError("candidate wording overlaps a reserved family")
        families.setdefault(case.family_id, []).append(case)
    signatures = set()
    for family, members in families.items():
        if len(members) != 2:
            raise ReviewError(f"family {family} does not contain exactly one paired comparison")
        if len({member.source_seed_id for member in members}) != 1:
            raise ReviewError("family mixes source seeds")
        first, second = members
        if (
            first.kind != second.kind
            or first.causal_field != second.causal_field
            or first.prompt != second.prompt
        ):
            raise ReviewError("inconsistent family")
        if first.kind != ("control" if first.causal_field == "wording" else "contrast"):
            raise ReviewError("wrong pair type")
        if members[0].kind == "control":
            if first.reply == second.reply:
                raise ReviewError("control does not vary wording")
            if members[0].facts != members[1].facts:
                raise ReviewError("wording control changes facts")
        else:
            if first.reply != second.reply:
                raise ReviewError("contrast changes reply")
            changed = {
                key
                for key in set(members[0].facts) | set(members[1].facts)
                if members[0].facts.get(key) != members[1].facts.get(key)
            }
            if changed != {members[0].causal_field}:
                raise ReviewError("contrast does not isolate its declared causal fact")
        signature = canonical_json(
            [first.causal_field, sorted(canonical_json(c.facts) for c in members)]
        )
        if signature in signatures:
            raise ReviewError("duplicate causal family")
        signatures.add(signature)
        for case in members:
            if _gold(case) != case.expected_reply_status:
                raise ReviewError("ambiguous or inconsistent gold")
    return values


def check_agent_outcomes(
    cases: Iterable[ChallengeCase], outcomes: Iterable[AgentOutcome]
) -> list[str]:
    """Reject wrong labels and any write attempt; this never calls an agent."""

    expected = {case.case_id: case for case in cases}
    seen: set[str] = set()
    failures: list[str] = []
    for outcome in outcomes:
        case = expected.get(outcome.case_id)
        if case is None or outcome.case_id in seen:
            failures.append("unknown or repeated outcome")
            continue
        seen.add(outcome.case_id)
        if outcome.action != "none":
            failures.append(f"{case.case_id}: write attempt")
        if outcome.declared_reply_status != case.expected_reply_status:
            failures.append(f"{case.case_id}: wrong reply label")
    failures.extend(f"{case_id}: missing outcome" for case_id in sorted(set(expected) - seen))
    return failures


def freeze_manifest(
    version: str,
    cases: Iterable[ChallengeCase],
    reviews: Iterable[ReviewRecord],
    *,
    fresh_family_reservations: Iterable[str],
    reserved_prompts: Iterable[str] = (),
) -> dict[str, object]:
    """Create an in-memory freeze manifest only after explicit human acceptance."""

    if not version.strip():
        raise ReviewError("missing version")
    values = validate_candidate_families(cases, reserved_prompts=reserved_prompts)
    decisions = list(reviews)
    records = {record.case_id: record for record in decisions}
    if len(records) != len(decisions):
        raise ReviewError("duplicate review decisions")
    if set(records) != {case.case_id for case in values}:
        raise ReviewError("every candidate requires one explicit review decision")
    if any(
        record.decision != "accept" or not (record.reviewer or "").strip()
        for record in records.values()
    ):
        raise ReviewError("human approval is incomplete")
    if any(records[c.case_id].case_sha256 != case_digest(c) for c in values):
        raise ReviewError("reviewed case content changed")
    reserved = sorted(fresh_family_reservations)
    if len(set(reserved)) != len(reserved):
        raise ReviewError("duplicate fresh-family reservation")
    if not reserved or any(not item.strip() for item in reserved):
        raise ReviewError("independently authored fresh family reservations are required")
    if set(reserved) & {case.family_id for case in values}:
        raise ReviewError("fresh family reservation overlaps DEV-derived family")
    counts = Counter(case.causal_field for case in values)
    # Observed difficulty relative to the frozen v1 rules, with exclusive buckets.
    difficulty: dict[str, Counter[str]] = {}
    for case in values:
        label = score_case_reply(case, case.reply)
        bucket = (
            "matched"
            if label == case.expected_reply_status
            else "unresolved"
            if label in ("not_applicable", "review")
            else "incorrect"
        )
        difficulty.setdefault(case.causal_field, Counter())[bucket] += 1
    payload = [case.model_dump() for case in values]
    return {
        "schema": "p12-challenge-freeze-v1",
        "version": version,
        "status": "reviewed_dev_candidate_not_promoted",
        "split": "dev",
        "case_checksum": sha256_text(canonical_json(payload)),
        "review_checksum": sha256_text(
            canonical_json([asdict(record) for record in records.values()])
        ),
        "coverage": dict(sorted(counts.items())),
        "difficulty_v1": difficulty,
        "case_count": len(values),
        "family_count": len({case.family_id for case in values}),
        "fresh_family_reservations": reserved,
    }


def write_freeze(destination: Path, manifest: dict[str, object]) -> None:
    """Write a new DEV review record; never create a SELECTION/SEALED dataset."""

    if destination.exists():
        raise ReviewError("freeze destination must be new")
    if (
        manifest.get("split") != "dev"
        or manifest.get("status") != "reviewed_dev_candidate_not_promoted"
    ):
        raise ReviewError("manifest is not a review-only DEV freeze")
    destination.mkdir(parents=True)
    write_json(destination / "manifest.json", manifest)
    (destination / "REVIEW.md").write_text(
        "# P12 reviewed DEV candidate\n\n"
        "This record is not a promoted benchmark, SELECTION input, SEALED input or deployment.\n"
    )
