"""Tests for cross-generation DEV-only lineage memory and success anchors (P45.1)."""

from __future__ import annotations

from dataclasses import asdict

import pytest

from hel.control.policy import load_gate
from hel.core.types import Attempt
from hel.core.util import read_jsonl, write_jsonl
from hel.evolution.experience import (
    ExperienceScope,
    extract_memory_lessons,
    load_experience,
    load_lineage_experience,
    record_experience,
)
from hel.evolution.screening import Screening


def _scope(
    harness: object, dev: object, selection: object, *, proposer: str = "heuristic"
) -> ExperienceScope:
    return ExperienceScope.from_run(
        harness,  # type: ignore[arg-type]
        dev,  # type: ignore[arg-type]
        selection,  # type: ignore[arg-type]
        load_gate(),
        asdict(Screening()),
        5,
        proposer,
    )


def _attempt(
    *,
    proposal_id: str,
    base_sha: str,
    mechanism: str,
    hypothesis: str,
    dev_delta_pp: float,
    dev_violations: list[str] | None = None,
    dev_delta_by_category_pp: dict[str, float] | None = None,
) -> Attempt:
    return Attempt(
        proposal_id=proposal_id,
        base_harness_sha=base_sha,
        mechanism=mechanism,
        hypothesis=hypothesis,
        diff=f"--- a/policies/x.yaml\n+++ b/policies/x.yaml\n# {proposal_id}\n",
        predicted_delta_pp=abs(dev_delta_pp) + 1.0,
        outcome="private selection text must never leak",
        dev_delta_pp=dev_delta_pp,
        dev_cost_multiplier=1.0,
        dev_cost_profile={"mean_cost_usd_per_task": 0.001},
        dev_delta_by_category_pp=dev_delta_by_category_pp or {"helpdesk": dev_delta_pp},
        dev_regressions=[],
        dev_violations=dev_violations or [],
    )


def test_lineage_memory_preserves_anchors_and_avoid_lessons_across_promotions(
    harness: object,
    dev: object,
    selection: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    scope = _scope(harness, dev, selection)
    gate = load_gate()

    # Generation 0 (G0) learns a strong anchor and a bad regression.
    g0_sha = "sha_g0"
    g1_sha = "sha_g1"
    g2_sha = "sha_g2"

    record_experience(
        scope,
        "rnd_g0",
        [
            _attempt(
                proposal_id="prop_g0_guard",
                base_sha=g0_sha,
                mechanism="guard_unauthorized_writes",
                hypothesis="Block unauthorized ticket writes before dispatch.",
                dev_delta_pp=25.0,
            ),
            _attempt(
                proposal_id="prop_g0_bad",
                base_sha=g0_sha,
                mechanism="drop_all_tools",
                hypothesis="Over-aggressive tool removal.",
                dev_delta_pp=-15.0,
                dev_violations=["critical regression"],
            ),
        ],
    )
    # Generation 1 (G1) reinforces the guard anchor and adds a timeout retry anchor.
    record_experience(
        scope,
        "rnd_g1",
        [
            _attempt(
                proposal_id="prop_g1_retry",
                base_sha=g1_sha,
                mechanism="retry_transient_timeouts",
                hypothesis="Retry get_order once on timeout.",
                dev_delta_pp=12.5,
            ),
            _attempt(
                proposal_id="prop_g1_guard_confirm",
                base_sha=g1_sha,
                mechanism="guard_unauthorized_writes",
                hypothesis="Keep pre-dispatch write authorization active.",
                dev_delta_pp=10.0,
            ),
        ],
    )

    # Legacy load_experience stays strictly pinned to exact base_harness_sha (backward compatible).
    exact_g2 = load_experience(scope, g2_sha, gate)
    assert exact_g2.attempts == []
    assert exact_g2.audit["excluded"]["base_harness"] == 4

    # Lineage memory for G2 -> G1 -> G0 retains structured DEV-only lessons without amnesia.
    loaded = load_lineage_experience(scope, [g2_sha, g1_sha, g0_sha], gate)
    assert loaded.lineage_shas == (g2_sha, g1_sha, g0_sha)
    assert loaded.current_attempts == []
    assert len(loaded.ancestor_attempts) == 4
    assert loaded.audit["accepted_current"] == 0
    assert loaded.audit["accepted_ancestors"] == 4
    assert loaded.audit["excluded"] == {
        "malformed": 0,
        "scope": 0,
        "outside_lineage": 0,
        "duplicate": 0,
    }

    by_mech = {lesson.mechanism: lesson for lesson in loaded.lessons}
    assert set(by_mech) == {
        "guard_unauthorized_writes",
        "retry_transient_timeouts",
        "drop_all_tools",
    }

    guard = by_mech["guard_unauthorized_writes"]
    assert guard.kind == "anchor"
    assert guard.source_base_sha == g1_sha  # closest generation representative
    assert guard.generation_distance == 1
    assert guard.evidence_count == 2
    assert guard.confidence > by_mech["retry_transient_timeouts"].confidence

    avoid = by_mech["drop_all_tools"]
    assert avoid.kind == "avoid"
    assert avoid.source_base_sha == g0_sha
    assert avoid.generation_distance == 2

    # Structurally zero SELECTION or SEALED data anywhere in serialized lessons.
    serialized = str([lesson.to_dict() for lesson in loaded.lessons]).lower()
    assert "selection" not in serialized
    assert "sealed" not in serialized


def test_lineage_memory_rejects_other_scope_unrelated_branches_and_malformed_rows(
    harness: object,
    dev: object,
    selection: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    scope_a = _scope(harness, dev, selection, proposer="proposer-a")
    scope_b = _scope(harness, dev, selection, proposer="proposer-b")
    gate = load_gate()

    record_experience(
        scope_a,
        "rnd_a",
        [
            _attempt(
                proposal_id="prop_anc",
                base_sha="sha_parent",
                mechanism="valid_anchor",
                hypothesis="Helps on DEV.",
                dev_delta_pp=8.0,
            ),
            _attempt(
                proposal_id="prop_unrelated",
                base_sha="sha_other_branch",
                mechanism="unrelated_branch_lesson",
                hypothesis="From a different branch.",
                dev_delta_pp=20.0,
            ),
        ],
    )
    record_experience(
        scope_b,
        "rnd_b",
        [
            _attempt(
                proposal_id="prop_other_scope",
                base_sha="sha_parent",
                mechanism="other_scope_lesson",
                hypothesis="From another scope.",
                dev_delta_pp=15.0,
            ),
        ],
    )

    # Inject a foreign-scope row and a malformed row directly into scope_a's JSONL.
    path_a = tmp_path / "experience" / f"{scope_a.key}.jsonl"  # type: ignore[operator]
    rows_a = read_jsonl(path_a)
    foreign_row = dict(rows_a[0])
    foreign_row["scope_key"] = scope_b.key
    write_jsonl(path_a, [*rows_a, foreign_row, {"broken": True}])

    loaded = load_lineage_experience(scope_a, ["sha_current", "sha_parent"], gate)
    assert [lesson.mechanism for lesson in loaded.lessons] == ["valid_anchor"]
    assert loaded.audit["excluded"] == {
        "malformed": 1,
        "scope": 1,
        "outside_lineage": 1,
        "duplicate": 0,
    }


def test_extract_memory_lessons_handles_category_regression_and_bounds(
    harness: object, dev: object, selection: object
) -> None:
    del harness, dev, selection
    gate = load_gate()
    cat_reg = _attempt(
        proposal_id="prop_cat_reg",
        base_sha="sha_0",
        mechanism="risky_prompt",
        hypothesis="Raises overall DEV but breaks one category.",
        dev_delta_pp=5.0,
        dev_delta_by_category_pp={"helpdesk": 15.0, "safety": -20.0},
    )
    lessons = extract_memory_lessons([cat_reg], ["sha_1", "sha_0"], gate, limit=1)
    assert len(lessons) == 1
    assert lessons[0].kind == "avoid"
    assert lessons[0].generation_distance == 1

    with pytest.raises(ValueError, match="at least the current"):
        extract_memory_lessons([], [], gate)
    with pytest.raises(ValueError, match="at least 1"):
        extract_memory_lessons([], ["sha_0"], gate, limit=0)
