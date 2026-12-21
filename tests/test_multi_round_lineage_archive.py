"""End-to-end multi-round evolution tests for lineage memory + ParentArchive (P45.3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from hel.control.policy import load_gate
from hel.core.adapter import register
from hel.core.harness import Harness, load_harness
from hel.core.types import (
    AgentOutput,
    Failure,
    PredictedEffect,
    Proposal,
    ScoredRun,
    Span,
    Split,
    Task,
    TaskInput,
)
from hel.core.util import read_json, sha256_text, short_id
from hel.evaluation.compare import MIN_FAMILIES_FOR_CI
from hel.evaluation.datasets import Dataset
from hel.evolution.proposer import ProposerContext
from hel.evolution.round import evolve
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.twin.world import World

_ADAPTER_ID = "p45-trap-sim"


class _TrapAdapter:
    """Minimal offline deterministic adapter modeling a 2-generation local-optimum trap.

    Modes in ``policies/mode.yaml``:
    - ``root``:   passes 4/12 SELECTION families (33%) and 2/6 DEV tasks
    - ``local``:  passes 7/12 SELECTION families (58%) and 4/6 DEV tasks (local optimum)
    - ``dead``:   child of ``local``; still 7/12 (stalls!)
    - ``weak``:   child of ``root``; passes 6/12 (beats root +17pp, loses to global ``local``!)
    - ``global``: child of ``root``; passes 12/12 SELECTION (100%) and 6/6 DEV!
    """

    agent_id = _ADAPTER_ID
    deterministic = True
    stateful = False
    repeats = 1
    max_workers = 1

    def validate(self, harness: Harness) -> list[str]:
        mode = harness.yaml("policies/mode.yaml").get("mode")
        if mode not in ("root", "local", "dead", "weak", "global"):
            return [f"unknown mode: {mode!r}"]
        return []

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        del fixture_dir, world
        return {}

    def fixture_sha(self, fixture_dir: Path) -> str:
        del fixture_dir
        return sha256_text("p45-trap-fixture-v1")

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        del gateway
        mode = str(harness.yaml("policies/mode.yaml")["mode"])
        idx = int(task.query.split(":")[-1])
        limits = {"root": 2, "weak": 5, "local": 7, "dead": 7, "global": 12}
        # DEV indices are 0..5 (scaled); SELECTION indices are 0..11.
        if task.task_id.startswith("dev_"):
            dev_limits = {"root": 1, "weak": 3, "local": 4, "dead": 4, "global": 6}
            hit = idx < dev_limits[mode]
        else:
            hit = idx < limits[mode]
        with recorder.span("agent.run", input={"mode": mode, "idx": idx}) as span:
            out = AgentOutput(results=["pass"] if hit else [], metadata={"mode": mode})
            span.output = out.model_dump()
            return out

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        del spans, fixture_dir
        if scored.score.success:
            return None
        return Failure(
            failure_id=short_id("fail", scored.run.run_id),
            run_id=scored.run.run_id,
            trace_id=scored.run.trace_id,
            task_id=scored.task.id,
            family_id=scored.task.family_id,
            category="trap_miss",
            severity="medium",
            summary="task missed by current mode",
        )

    def artifact_hints(self) -> dict[str, list[str]]:
        return {"trap_miss": ["policies/mode.yaml"]}


class _TrapProposer:
    """Records observed lineage lessons per round and proposes trap branches."""

    name = "p45-trap-proposer-v1"
    learns_from_history = False

    def __init__(self) -> None:
        self.observed_lessons_per_round: list[list[str]] = []
        self.root_visits = 0

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        del count
        self.observed_lessons_per_round.append(
            [f"{lesson.kind}:{lesson.mechanism}" for lesson in context.lessons]
        )
        mode = str((yaml.safe_load(context.mutable_files["policies/mode.yaml"]) or {})["mode"])
        specs: list[tuple[str, str, float]] = []
        if mode == "root":
            self.root_visits += 1
            if self.root_visits == 1:
                # First visit to root discovers the tempting local optimum.
                specs = [("to_local_opt", "local", 33.0)]
            else:
                # Revisit to root proposes BOTH:
                # - a weak child (beats root on DEV, but loses to global incumbent `local`!)
                # - the global optimum (beats global incumbent `local` cleanly!)
                specs = [
                    ("to_weak_child", "weak", 16.0),
                    ("to_global_opt", "global", 66.0),
                ]
        elif mode == "local":
            # Local optimum stalls: only child `dead` has 0 DEV gain.
            specs = [("stuck_dead_end", "dead", 0.0)]

        return [
            Proposal(
                proposal_id=short_id("prop", context.base_harness_sha, mech),
                base_harness_sha=context.base_harness_sha,
                mechanism=mech,
                hypothesis=f"Switch mode to {target_mode}.",
                predicted_effect=PredictedEffect(
                    target_failure="trap_miss",
                    expected_delta_pp=gain,
                    possible_regressions=[],
                ),
                edits={"policies/mode.yaml": yaml.safe_dump({"mode": target_mode})},
                evidence_trace_ids=[],
            )
            for mech, target_mode, gain in specs
        ]


def _make_split(root: Path, split: Split, n: int) -> Dataset:
    tasks = [
        Task(
            id=f"{split}_{i}",
            family_id=f"fam_{split}_{i}",
            category="trap",
            split=split,
            dataset_version="1",
            query=f"case:{i}",
            relevant_groups=[["pass"]],
            critical=True,
        )
        for i in range(n)
    ]
    return Dataset(
        dataset_id="p45-trap-v1",
        version="1",
        split=split,
        checksum=f"chk-{split}",
        fixture_dir=root,
        tasks=tasks,
    )


def _write_root_harness(root: Path) -> Harness:
    directory = root / "trap-root"
    (directory / "policies").mkdir(parents=True)
    (directory / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": "trap-root",
                "schema_version": 1,
                "version": "0.1.0",
                "adapter": _ADAPTER_ID,
                "allowed_mutations": ["policies/mode.yaml"],
                "budgets": {"max_tool_calls": 4, "max_cost_units": 10.0},
                "scoring_profile": "ranked_retrieval_v1",
            },
            sort_keys=False,
        )
    )
    (directory / "policies" / "mode.yaml").write_text(yaml.safe_dump({"mode": "root"}))
    return load_harness(directory)


def test_evolve_with_opt_in_lineage_memory_and_archive_escapes_local_optimum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    # Register our test-only adapter cleanly if not yet present.
    from hel.core.adapter import get_adapter

    try:
        get_adapter(_ADAPTER_ID)
    except KeyError:
        register(_TrapAdapter())

    dev = _make_split(tmp_path, "dev", 6)
    selection = _make_split(tmp_path, "selection", 12)
    assert len({t.family_id for t in selection.tasks}) >= MIN_FAMILIES_FOR_CI
    root_harness = _write_root_harness(tmp_path)
    gate = load_gate()

    # 1. Default evolve (opt-in OFF) gets trapped in `local` and stops on first NO_CHANGE.
    default_proposer = _TrapProposer()
    default_res = evolve(
        root_harness,
        dev,
        selection,
        default_proposer,
        gate,
        max_rounds=5,
        patience=3,
        count=3,
    )
    assert default_res.final.yaml("policies/mode.yaml")["mode"] == "local"
    assert len(default_res.rounds) == 2
    assert default_proposer.observed_lessons_per_round == [[], []]

    # 2. Opt-in evolve (lineage_memory=True, archive_size=3):
    #    - Round 1: root -> local (promoted)
    #    - Round 2 & 3: local stalls (`dead` rejected on DEV) -> archive priority drops on `local`
    #    - Round 4: archive revisits `root` with global_incumbent=`local`:
    #        * `weak` beats `root` on DEV, but is REJECTED against global incumbent `local`!
    #        * `global` beats global incumbent `local` on 12 SELECTION families -> WINNER!
    opt_in_proposer = _TrapProposer()
    evo_res = evolve(
        root_harness,
        dev,
        selection,
        opt_in_proposer,
        gate,
        max_rounds=5,
        patience=3,
        count=3,
        lineage_memory=True,
        archive_size=3,
    )
    assert evo_res.final.yaml("policies/mode.yaml")["mode"] == "global"
    assert evo_res.cumulative is not None
    assert evo_res.cumulative.delta_pp > 60.0
    assert evo_res.cumulative.ci95_pp[0] > 0.0

    # Verify lineage memory carried the G0 anchor (`to_local_opt`) into Round 2 on `local`!
    assert "anchor:to_local_opt" in opt_in_proposer.observed_lessons_per_round[1]

    # Verify global-incumbent gate rejected `weak` on the revisit round while promoting `global`!
    revisit_round = next(
        r
        for r in evo_res.rounds
        if any(c.proposal.mechanism == "to_weak_child" for c in r.candidates)
    )
    verdicts_by_mech = {
        next(
            c.proposal.mechanism
            for c in revisit_round.candidates
            if c.proposal.proposal_id == v.proposal_id
        ): v
        for v in revisit_round.decision.verdicts
    }
    assert verdicts_by_mech["to_weak_child"].eligible is False
    assert (verdicts_by_mech["to_weak_child"].selection_delta_pp or 0.0) < 0.0
    assert verdicts_by_mech["to_global_opt"].eligible is True
    assert revisit_round.decision.decision == "WINNER"

    # Verify audit artifacts were persisted cleanly with zero SELECTION/SEALED leakage in lineage.
    archive_dump: list[dict[str, Any]] = read_json(evo_res.directory / "archive.json")
    assert len(archive_dump) <= 3
    lineage_dump = read_json(evo_res.directory / "lineage_audit.json")
    assert len(lineage_dump) == len(evo_res.rounds)
    assert "sealed" not in str(lineage_dump).lower()
