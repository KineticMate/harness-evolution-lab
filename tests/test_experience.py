"""Scope and leakage boundaries for DEV-only experience memory."""

from __future__ import annotations

from dataclasses import asdict, replace

from hel.control.policy import load_gate
from hel.core.types import Attempt
from hel.core.util import read_jsonl, write_json, write_jsonl
from hel.evolution.experience import (
    ExperienceEntry,
    ExperienceScope,
    import_compatible_rounds,
    load_experience,
    record_experience,
)
from hel.evolution.round import run_round
from hel.evolution.screening import Screening


def _scope(harness, dev, selection, *, count=5, screening=None, gate=None, proposer="heuristic"):
    return ExperienceScope.from_run(
        harness,
        dev,
        selection,
        gate or load_gate(),
        screening or asdict(Screening()),
        count,
        proposer,
    )


def _attempt(base: str, outcome: str = "selection outcome must stay private") -> Attempt:
    return Attempt(
        proposal_id="prop_one",
        base_harness_sha=base,
        mechanism="rewrite",
        hypothesis="h",
        diff="--- a/policies/query-rewrite.yaml\n+++ b/policies/query-rewrite.yaml\n",
        predicted_delta_pp=8.0,
        outcome=outcome,
        dev_delta_pp=4.0,
        dev_cost_multiplier=1.0,
        dev_cost_profile={"mean_cost_usd_per_task": 0.001},
        dev_delta_by_category_pp={"search": 4.0},
        dev_regressions=[],
    )


def test_memory_is_dev_only_and_rejudges_current_gate(
    harness, dev, selection, monkeypatch, tmp_path
):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    scope = _scope(harness, dev, selection)
    assert record_experience(scope, "rnd_one", [_attempt(harness.sha)]) == 1
    assert record_experience(scope, "rnd_one", [_attempt(harness.sha)]) == 0
    row = read_jsonl(tmp_path / "experience" / f"{scope.key}.jsonl")[0]
    assert "outcome" not in row
    assert "selection" not in str(row)
    loaded = load_experience(scope, harness.sha, load_gate())
    assert loaded.audit["accepted"] == 1
    assert loaded.attempts[0].outcome == "DEV improved (+4.00 pp)"


def test_scope_includes_selection_gate_screening_and_count(harness, dev, selection):
    base = _scope(harness, dev, selection)
    changed_gate = load_gate().model_copy(
        update={"selection": load_gate().selection.model_copy(update={"min_improvement_pp": 3.0})}
    )
    assert base.key != _scope(harness, dev, selection, gate=changed_gate).key
    assert base.key != _scope(harness, dev, selection, count=3).key
    assert base.key != _scope(harness, dev, selection, proposer="other").key
    assert base.key != _scope(harness, dev, selection, screening=asdict(Screening("random"))).key
    other = replace(selection, checksum="different")
    assert base.key != _scope(harness, dev, other).key


def test_memory_rejects_other_scope_base_and_malformed(
    harness, dev, selection, monkeypatch, tmp_path
):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    scope = _scope(harness, dev, selection)
    record_experience(scope, "rnd_one", [_attempt(harness.sha)])
    path = tmp_path / "experience" / f"{scope.key}.jsonl"
    rows = read_jsonl(path)
    wrong_scope = dict(rows[0])
    wrong_scope["scope_key"] = "wrong"
    write_jsonl(path, [*rows, wrong_scope, {"broken": True}])
    loaded = load_experience(scope, "other", load_gate())
    assert not loaded.attempts
    assert loaded.audit["excluded"] == {
        "malformed": 1,
        "scope": 1,
        "base_harness": 1,
        "duplicate": 0,
    }


def test_memory_skips_a_corrupted_jsonl_line(harness, dev, selection, monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    scope = _scope(harness, dev, selection)
    record_experience(scope, "rnd_one", [_attempt(harness.sha)])
    path = tmp_path / "experience" / f"{scope.key}.jsonl"
    path.write_text(path.read_text() + "{not-json}\n")
    loaded = load_experience(scope, harness.sha, load_gate())
    assert len(loaded.attempts) == 1
    assert loaded.audit["excluded"]["malformed"] == 1


def test_import_requires_exact_scope_declaration(harness, dev, selection, monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    scope = _scope(harness, dev, selection)
    root = tmp_path / "rounds"
    for name, declaration in (
        ("legacy", None),
        ("other", {"key": "wrong"}),
        ("good", scope.describe()),
    ):
        directory = root / name
        directory.mkdir(parents=True)
        write_json(directory / "config.json", {"experience_scope": declaration})
        write_json(directory / "attempts.json", [_attempt(harness.sha).model_dump()])
    assert import_compatible_rounds(scope) == {
        "imported": 1,
        "missing_scope": 1,
        "mismatched_scope": 1,
        "malformed": 0,
    }
    assert [
        item.proposal_id for item in load_experience(scope, harness.sha, load_gate()).attempts
    ] == ["prop_one"]


def test_entry_schema_rejects_selection_data(harness, dev, selection):
    scope = _scope(harness, dev, selection)
    row = asdict(ExperienceEntry.from_attempt(scope, "rnd_one", _attempt(harness.sha)))
    row["selection_delta_pp"] = 100.0
    try:
        ExperienceEntry.from_dict(row)
    except ValueError:
        pass
    else:
        raise AssertionError("selection data must not enter experience memory")


def test_round_persists_declared_scope_and_dev_attempts(
    harness, dev, selection, monkeypatch, tmp_path
):
    from hel.adapters.search.proposer import HeuristicSearchProposer
    from hel.core.util import read_json

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    result = run_round(harness, dev, selection, HeuristicSearchProposer(), load_gate(), count=1)
    config = read_json(result.directory / "config.json")
    scope = _scope(harness, dev, selection, count=1, proposer="heuristic-search-v1")
    assert config["experience_scope"] == scope.describe()
    loaded = load_experience(scope, harness.sha, load_gate())
    assert [entry.proposal_id for entry in loaded.attempts] == [result.attempts[0].proposal_id]
    assert "selection" not in loaded.attempts[0].outcome


def test_identical_cached_evidence_is_presented_once_across_rounds(
    harness, dev, selection, monkeypatch, tmp_path
):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    scope = _scope(harness, dev, selection)
    for rid in ("rnd_a", "rnd_b"):
        record_experience(scope, rid, [_attempt(harness.sha)])
    assert len(read_jsonl(tmp_path / "experience" / f"{scope.key}.jsonl")) == 2
    loaded = load_experience(scope, harness.sha, load_gate())
    assert len(loaded.attempts) == 1
    assert loaded.audit["excluded"]["duplicate"] == 1
