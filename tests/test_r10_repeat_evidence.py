"""R10: complete, repeat-order-invariant DEV evidence."""

from __future__ import annotations

from pathlib import Path

import pytest

from hel.control.policy import load_gate
from hel.core.types import (
    AgentOutput,
    Failure,
    PredictedEffect,
    Proposal,
    RunRecord,
    Score,
    ScoredRun,
    Task,
)
from hel.core.util import read_json
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate
from hel.evolution.evidence import analyze_repeats, repeat_evidence_archive
from hel.evolution.proposer import ProposerContext
from hel.evolution.round import run_round


class RepeatAdapter:
    def diagnose(self, scored, spans, fixture_dir):
        del spans, fixture_dir
        if scored.score.success:
            return None
        category = str(scored.run.output.metadata["category"])
        return Failure(
            failure_id=f"failure-{scored.run.run_id}",
            run_id=scored.run.run_id,
            trace_id=scored.run.trace_id,
            task_id=scored.task.id,
            family_id=scored.task.family_id,
            category=category,
            severity="critical",
            summary=category,
            evidence={"task": scored.task.id},
        )

    def artifact_hints(self):
        return {"wrong_target": ["prompts/system.md"]}


def _task(task_id: str) -> Task:
    return Task(
        id=task_id,
        family_id=f"family-{task_id}",
        category="orders",
        split="dev",
        dataset_version="test",
        query=f"request {task_id}",
        critical=True,
    )


def _run(
    task: Task, repeat: int, success: bool, category: str, cost: float, harness_sha: str
) -> ScoredRun:
    return ScoredRun(
        task=task,
        run=RunRecord(
            run_id=f"run-{task.id}-{repeat}",
            trace_id=f"trace-{task.id}-{repeat}",
            task_id=task.id,
            harness_sha=harness_sha,
            fixture_sha="b" * 64,
            mode="fresh",
            status="ok",
            output=AgentOutput(results=[], metadata={"category": category}),
            cost_units=cost,
        ),
        score=Score(
            success=success,
            recall=float(success),
            mrr=float(success),
            forbidden_hits=0,
            hit_groups=0,
            n_groups=0,
        ),
    )


def test_second_repeat_failure_is_archived_and_order_invariant(monkeypatch, harness) -> None:
    import hel.evolution.evidence as evidence_module

    monkeypatch.setattr(evidence_module, "load_spans", lambda _: [])
    tasks = [_task("one"), _task("two")]
    dataset = Dataset("repeat-test", "test", "dev", "c" * 64, Path("."), tasks)
    repeats = [
        [
            _run(tasks[0], 0, True, "", 1.0, harness.sha),
            _run(tasks[1], 0, True, "", 2.0, harness.sha),
        ],
        [
            _run(tasks[0], 1, False, "wrong_target", 3.0, harness.sha),
            _run(tasks[1], 1, True, "", 4.0, harness.sha),
        ],
    ]

    failures, pack = analyze_repeats(harness, dataset, repeats, RepeatAdapter())
    archive = repeat_evidence_archive(repeats, failures)
    shuffled_failures, shuffled_pack = analyze_repeats(
        harness, dataset, list(reversed(repeats)), RepeatAdapter()
    )

    assert [failure.run_id for failure in failures] == ["run-one-1"]
    assert pack == shuffled_pack
    assert pack.baseline_metrics["n_observations"] == 4
    assert archive == repeat_evidence_archive(list(reversed(repeats)), shuffled_failures)
    assert archive["tasks"]["one"]["failures_count"] == 1
    assert failures[0].evidence["matched_success_trace_ids"] == ["trace-one-0"]


def test_repeat_validation_rejects_mixed_identity_and_bad_diagnosis(monkeypatch, harness) -> None:
    import hel.evolution.evidence as evidence_module

    monkeypatch.setattr(evidence_module, "load_spans", lambda _: [])
    task = _task("one")
    dataset = Dataset("repeat-test", "test", "dev", "c" * 64, Path("."), [task])
    first = _run(task, 0, True, "", 1.0, harness.sha)
    second = _run(task, 1, False, "wrong_target", 1.0, harness.sha)
    mixed = second.model_copy(
        update={"run": second.run.model_copy(update={"fixture_sha": "d" * 64})}
    )
    with pytest.raises(ValueError, match="mixes fixtures"):
        analyze_repeats(harness, dataset, [[first], [mixed]], RepeatAdapter())

    class WrongRun(RepeatAdapter):
        def diagnose(self, scored, spans, fixture_dir):
            failure = super().diagnose(scored, spans, fixture_dir)
            return failure.model_copy(update={"run_id": "wrong"}) if failure else None

    with pytest.raises(ValueError, match="does not match"):
        analyze_repeats(harness, dataset, [[first], [second]], WrongRun())


def test_archive_rejects_diagnosis_for_a_success(harness) -> None:
    task = _task("one")
    scored = _run(task, 0, True, "", 1.0, harness.sha)
    invalid = Failure(
        failure_id="bad",
        run_id=scored.run.run_id,
        trace_id=scored.run.trace_id,
        task_id=scored.task.id,
        family_id=scored.task.family_id,
        category="wrong_target",
        severity="low",
        summary="bad",
        evidence={},
    )
    with pytest.raises(ValueError, match="failed observation"):
        repeat_evidence_archive([[scored]], [invalid])


class _NoopProposer:
    name = "r10-noop"
    learns_from_history = False

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        del count
        return [
            Proposal(
                proposal_id="r10-noop",
                base_harness_sha=context.base_harness_sha,
                mechanism="test",
                hypothesis="test",
                predicted_effect=PredictedEffect(expected_delta_pp=1.0, target_failure="r10"),
                evidence_trace_ids=[],
                edits={},
            )
        ]


class _CandidateProposer:
    name = "r10-candidate"
    learns_from_history = False

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        del count
        policy = context.mutable_files["policies/constraints.yaml"].replace(
            'negation_handling: "off"', "negation_handling: filter"
        )
        return [
            Proposal(
                proposal_id="r10-candidate",
                base_harness_sha=context.base_harness_sha,
                mechanism="test",
                hypothesis="test",
                predicted_effect=PredictedEffect(expected_delta_pp=1.0, target_failure="r10"),
                evidence_trace_ids=[],
                edits={"policies/constraints.yaml": policy},
            )
        ]


def test_round_persists_repeat_archive_from_real_evaluation(
    monkeypatch, harness, dev, selection
) -> None:
    import hel.evolution.round as round_module

    baseline = evaluate(harness, dev, repeat=40)
    second = evaluate(harness, dev, repeat=41)
    changed_score = second[0].score.model_copy(update={"success": False})
    repeats = [baseline, [second[0].model_copy(update={"score": changed_score}), *second[1:]]]
    monkeypatch.setattr(round_module, "evaluate_repeats", lambda *_: repeats)

    result = run_round(harness, dev, selection, _NoopProposer(), load_gate())
    archive = read_json(result.directory / "repeat_evidence.json")

    assert archive["n_repeats"] == 2
    assert archive["n_observations"] == 2 * len(dev.tasks)
    assert archive["tasks"][dev.tasks[0].id]["failures_count"] == 1


def test_candidate_second_repeat_regression_is_recorded(
    monkeypatch, harness, dev, selection
) -> None:
    import hel.evolution.round as round_module

    champion_runs = [evaluate(harness, dev, repeat=50), evaluate(harness, dev, repeat=51)]

    def runs_for(current, dataset):
        del dataset
        if current.sha == harness.sha:
            return champion_runs
        candidate = []
        for repeat_index, repeat in enumerate(champion_runs):
            copied = [
                item.model_copy(
                    update={"run": item.run.model_copy(update={"harness_sha": current.sha})}
                )
                for item in repeat
            ]
            if repeat_index == 1:
                copied[0] = copied[0].model_copy(
                    update={"score": copied[0].score.model_copy(update={"success": False})}
                )
            candidate.append(copied)
        return candidate

    monkeypatch.setattr(round_module, "evaluate_repeats", runs_for)
    result = run_round(harness, dev, selection, _CandidateProposer(), load_gate())
    attempt = next(item for item in result.attempts if item.proposal_id == "r10-candidate")

    assert attempt.dev_regressions
    regression = attempt.dev_regressions[0]
    assert regression["matched_success_trace_ids"] == sorted(
        [champion_runs[0][0].run.trace_id, champion_runs[1][0].run.trace_id]
    )
    total_cost = sum(item.run.cost_units for repeat in champion_runs for item in repeat)
    assert attempt.dev_cost_profile["mean_cost_usd_per_task"] == pytest.approx(
        total_cost / (2 * len(dev.tasks))
    )
