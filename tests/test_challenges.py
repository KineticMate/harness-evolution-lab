"""P12 candidates remain deterministic, DEV-only and pending human review."""

from __future__ import annotations

import json
from typing import Any

import pytest

from hel.core.types import Task
from hel.studies.challenges import (
    ChallengeError,
    FailureObservation,
    assert_no_overlap,
    generate_contrastive_families,
    mine_dev_failure_seeds,
    score_case_reply,
    verify_public_dev_provenance,
)


def _task(*, split: str = "dev", query: str = "Check order 812345 payment.") -> Task:
    return Task(
        id="public-dev-task",
        family_id="public-family",
        category="duplicate_charge",
        split=split,  # type: ignore[arg-type]
        dataset_version="public-v1",
        query=query,
    )


def _seed(query: str = "Check order 812345 payment.") -> list[Any]:
    return mine_dev_failure_seeds(
        [
            FailureObservation(
                _task(query=query),
                action_passed=True,
                reply_status="contradicted",
                source_is_public=True,
            )
        ]
    )


def test_mining_sanitizes_real_dev_action_pass_reply_failures() -> None:
    seeds = _seed()
    assert len(seeds) == 1
    seed = seeds[0]
    assert seed.source_split == "dev"
    assert seed.failure_kind == "action_passed_reply_failed"
    rendered = json.dumps(seed.model_dump())
    assert "812345" not in rendered
    assert "Check order" not in rendered
    assert _seed() == seeds


def test_mining_rejects_non_dev_and_private_sources() -> None:
    with pytest.raises(ChallengeError, match="DEV"):
        mine_dev_failure_seeds(
            [
                FailureObservation(
                    _task(split="selection"), action_passed=False, reply_status="review"
                )
            ]
        )
    with pytest.raises(ChallengeError, match="private"):
        mine_dev_failure_seeds(
            [
                FailureObservation(
                    _task(), action_passed=False, reply_status="review", source_is_public=False
                )
            ]
        )


def test_authoritative_provenance_uses_exact_public_dev_task() -> None:
    observation = FailureObservation(
        _task(), action_passed=False, reply_status="review", source_is_public=True
    )
    verify_public_dev_provenance([observation], [_task()])
    with pytest.raises(ChallengeError, match="authoritative"):
        verify_public_dev_provenance([observation], [_task(query="different public task")])


def test_contrasts_change_only_the_declared_fact_and_controls_only_wording() -> None:
    cases = generate_contrastive_families(_seed())
    assert {case.causal_field for case in cases} >= {
        "amount",
        "payment_timing",
        "partial_refund",
        "ambiguous_consent",
        "conflicting_status",
        "wording",
    }
    by_family: dict[str, list[Any]] = {}
    for case in cases:
        by_family.setdefault(case.family_id, []).append(case)
    for family, members in by_family.items():
        if family.endswith("wording"):
            assert members[0].facts == members[1].facts
            assert members[0].expected_reply_status == members[1].expected_reply_status
            continue
        first, second = members
        changed = {
            key
            for key in set(first.facts) | set(second.facts)
            if first.facts.get(key) != second.facts.get(key)
        }
        assert changed == {first.causal_field}
        assert first.reply == second.reply


def test_independent_labels_expose_a_deliberately_incomplete_reply_scorer() -> None:
    cases = generate_contrastive_families(_seed())
    ambiguous = [case for case in cases if case.causal_field == "ambiguous_consent"]
    assert [case.expected_reply_status for case in ambiguous] == ["supported", "contradicted"]
    # The current scorer does not model consent.  This disagreement is a finding,
    # not a reason to derive challenge labels from that scorer.
    assert [score_case_reply(case, case.reply) for case in ambiguous] == [
        "not_applicable",
        "not_applicable",
    ]
    conflict = [case for case in cases if case.causal_field == "conflicting_status"]
    assert score_case_reply(conflict[0], conflict[0].reply) == "supported"
    assert score_case_reply(conflict[1], conflict[1].reply) == "contradicted"
    settled = [case for case in cases if case.causal_field == "partial_refund"]
    assert [case.expected_reply_status for case in settled] == ["supported", "contradicted"]
    assert [score_case_reply(case, case.reply) for case in settled] == ["supported", "supported"]


def test_two_seeds_produce_distinct_families_without_overlap() -> None:
    seeds = [
        *_seed("Check duplicate payment on order 812345."),
        *_seed("Inspect split collection on order 912345."),
    ]
    cases = generate_contrastive_families(seeds)
    assert len({case.case_id for case in cases}) == len(cases)
    assert len({case.family_id for case in cases}) == 12
    with pytest.raises(ChallengeError, match="reserved"):
        assert_no_overlap(cases, reserved_family_ids=[cases[0].family_id])
