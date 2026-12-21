"""Tests for bounded ParentArchive and global-incumbent SELECTION gate (P45.2)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from hel.control.policy import load_gate
from hel.core.harness import Harness
from hel.core.types import AgentOutput, RunRecord, Score, ScoredRun, Task
from hel.evaluation.datasets import Dataset
from hel.evolution.operators import (
    OperatorPlan,
    ParentArchive,
    evaluate_against_global_incumbent,
    select_parent,
)


def _fake_harness(template: Harness, sha: str) -> Harness:
    return replace(template, sha=sha)


def _selection_dataset(root: Path, n_families: int = 12) -> Dataset:
    tasks = [
        Task(
            id=f"sel_t{i}",
            family_id=f"fam_{i}",
            category="helpdesk",
            split="selection",
            dataset_version="1",
            query=f"query {i}",
            critical=True,
        )
        for i in range(n_families)
    ]
    return Dataset(
        dataset_id="archive-trap-v1",
        version="1",
        split="selection",
        checksum="trap-sel",
        fixture_dir=root,
        tasks=tasks,
    )


def _scored_runs(dataset: Dataset, harness_sha: str, pass_mask: list[bool]) -> list[ScoredRun]:
    runs: list[ScoredRun] = []
    for task, passed in zip(dataset.tasks, pass_mask, strict=True):
        run = RunRecord(
            run_id=f"run_{harness_sha[:6]}_{task.id}",
            trace_id=f"tr_{harness_sha[:6]}_{task.id}",
            task_id=task.id,
            harness_sha=harness_sha,
            fixture_sha="fixture_sha_const",
            mode="fresh",
            status="ok",
            output=AgentOutput(results=["ok"] if passed else []),
            cost_units=1.0,
            latency_ms=10.0,
            tool_calls=1,
            live_tool_calls=1,
        )
        score = Score(
            success=passed,
            recall=1.0 if passed else 0.0,
            mrr=1.0 if passed else 0.0,
            forbidden_hits=0,
            hit_groups=1 if passed else 0,
            n_groups=1,
        )
        runs.append(ScoredRun(task=task, run=run, score=score))
    return runs


def test_global_incumbent_gate_rejects_child_that_beats_weak_parent_but_loses_to_incumbent(
    harness: Harness, tmp_path: Path
) -> None:
    dataset = _selection_dataset(tmp_path, n_families=12)
    gate = load_gate().selection

    weak_parent = _fake_harness(harness, "sha_p0_weak")
    global_incumbent = _fake_harness(harness, "sha_c1_global")
    child_from_weak = _fake_harness(harness, "sha_child_mid")

    # P0 passes 3/12 (25%), global incumbent C1 passes 9/12 (75%),
    # child_from_weak passes 7/12 (58% — +33 pp over P0, but -17 pp vs global C1!).
    p0_runs = _scored_runs(dataset, weak_parent.sha, [i < 3 for i in range(12)])
    c1_runs = _scored_runs(dataset, global_incumbent.sha, [i < 9 for i in range(12)])
    child_runs = _scored_runs(dataset, child_from_weak.sha, [i < 7 for i in range(12)])

    # Naive parent-only comparison would look like a huge win (+33 pp over P0).
    naive_vs_parent = evaluate_against_global_incumbent(
        "rnd_naive",
        "prop_mid",
        source_parent_sha=weak_parent.sha,
        global_incumbent_sha=weak_parent.sha,
        candidate_sha=child_from_weak.sha,
        global_incumbent_runs=p0_runs,
        candidate_runs=child_runs,
        dataset=dataset,
        gate=gate,
    )
    assert naive_vs_parent.decision.decision == "WINNER"

    # Enforced global-incumbent gate compares against C1 and rejects cleanly (NO_CHANGE).
    global_verdict = evaluate_against_global_incumbent(
        "rnd_global",
        "prop_mid",
        source_parent_sha=weak_parent.sha,
        global_incumbent_sha=global_incumbent.sha,
        candidate_sha=child_from_weak.sha,
        global_incumbent_runs=c1_runs,
        candidate_runs=child_runs,
        dataset=dataset,
        gate=gate,
    )
    assert global_verdict.status == "REJECTED"
    assert global_verdict.decision.decision == "NO_CHANGE"
    assert global_verdict.report.delta_pp < 0


def test_archive_escapes_two_generation_local_optimum_trap_under_global_gate(
    harness: Harness, tmp_path: Path
) -> None:
    """DGM/HGM falsification test: incumbent-v1 stalls at G1_local; archive revisits G0 -> G2."""
    dataset = _selection_dataset(tmp_path, n_families=12)
    gate = load_gate().selection

    g0 = _fake_harness(harness, "sha_g0_root")
    g1_local = _fake_harness(harness, "sha_g1_local")
    g2_global = _fake_harness(harness, "sha_g2_global")

    # Round 1: G0 (50% DEV) produces G1_local (75% DEV, 75% SELECTION — local optimum).
    archive = ParentArchive(max_size=3)
    archive.record(g0, dev_score=0.50, parent_sha=None, round_added=0, global_incumbent_sha=g0.sha)
    archive.record(
        g1_local,
        dev_score=0.75,
        parent_sha=g0.sha,
        round_added=1,
        global_incumbent_sha=g1_local.sha,
    )
    archive.record_branch_outcome(g0.sha, promoted=True, best_child_delta_pp=25.0)

    # Round 2: try branching from G1_local first, and suppose all children stall (no gain).
    pick_r2 = archive.select_next_parent(g1_local)
    assert pick_r2.parent.sha == g1_local.sha
    assert not pick_r2.requires_global_baseline_gate

    # incumbent-v1 has no escape path: it will keep returning g1_local forever.
    assert select_parent(OperatorPlan(), g1_local).parent is g1_local

    # Record two stalled rounds on G1_local -> archive priority shifts to revisit G0.
    archive.record_branch_outcome(g1_local.sha, promoted=False, best_child_delta_pp=0.0)
    archive.record_branch_outcome(g1_local.sha, promoted=False, best_child_delta_pp=0.0)

    pick_r3 = archive.select_next_parent(g1_local)
    assert pick_r3.parent.sha == g0.sha
    assert pick_r3.requires_global_baseline_gate is True
    assert pick_r3.global_incumbent.sha == g1_local.sha

    # Branching from G0 reaches G2_global (12/12 = 100% on SELECTION vs G1_local's 7/12 = 58.3%).
    g1_runs = _scored_runs(dataset, g1_local.sha, [i < 7 for i in range(12)])
    g2_runs = _scored_runs(dataset, g2_global.sha, [True] * 12)
    verdict = evaluate_against_global_incumbent(
        "rnd_3",
        "prop_g2_global",
        source_parent_sha=g0.sha,
        global_incumbent_sha=g1_local.sha,
        candidate_sha=g2_global.sha,
        global_incumbent_runs=g1_runs,
        candidate_runs=g2_runs,
        dataset=dataset,
        gate=gate,
    )
    assert verdict.status == "ELIGIBLE_FOR_RELEASE_CHECK"
    assert verdict.decision.decision == "WINNER"
    assert verdict.decision.winner_sha == g2_global.sha
    assert verdict.report.delta_pp > 40.0
    assert verdict.report.ci95_pp[0] > 0


def test_archive_bounds_never_evict_incumbent_and_lineage_is_cycle_safe(harness: Harness) -> None:
    g0 = _fake_harness(harness, "sha_0")
    g1 = _fake_harness(harness, "sha_1")
    g2 = _fake_harness(harness, "sha_2")

    archive = ParentArchive(max_size=2)
    archive.record(g0, dev_score=0.90, global_incumbent_sha=g0.sha)
    archive.record(g1, dev_score=0.40, parent_sha=g0.sha, global_incumbent_sha=g0.sha)
    # Inserting g2 with higher score evicts g1 (never global incumbent g0).
    archive.record(g2, dev_score=0.80, parent_sha=g0.sha, global_incumbent_sha=g0.sha)
    assert len(archive) == 2
    assert {e.harness.sha for e in archive.entries} == {g0.sha, g2.sha}
    assert archive.lineage_for(g2.sha) == (g2.sha, g0.sha)

    # allow_revisit=False always pins strictly to global_incumbent.
    pinned = archive.select_next_parent(g0, allow_revisit=False)
    assert pinned.parent is g0
    assert not pinned.requires_global_baseline_gate

    with pytest.raises(ValueError, match="between 1 and 8"):
        ParentArchive(max_size=0)
