"""Offline regression checks for the evolution roadmap."""

import pytest

from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.control.policy import load_gate
from hel.core.util import read_json
from hel.evolution.round import evolve, run_round
from hel.evolution.screening import Screening, screen


def test_run_identity_and_budget_stop(harness, dev, selection):
    gate = load_gate()
    proposer = HeuristicSearchProposer()

    def run(count=2, seed=0, policy=gate):
        return evolve(
            harness,
            dev,
            selection,
            proposer,
            policy,
            count=count,
            screening=Screening(seed=seed),
            should_stop=lambda: "budget",
        )

    strict = gate.model_copy(
        update={"selection": gate.selection.model_copy(update={"min_improvement_pp": 99.0})}
    )
    results = [run(), run(), run(5), run(seed=1), run(policy=strict)]
    assert len({r.evolution_id for r in results}) == 5
    assert len({r.rounds[0].round_id for r in results}) == 5
    summaries = [read_json(r.directory / "summary.json") for r in results]
    assert len({s["config_sha"] for s in summaries}) == 4
    assert summaries[0]["config_sha"] == summaries[1]["config_sha"]
    assert all(s["stop_reason"] == "budget" for s in summaries)
    assert results[0].final.sha == results[0].rounds[0].decision.winner_sha
    assert results[-1].final.sha == harness.sha
    for result, n in zip(results, [2, 2, 5, 2, 2], strict=True):
        directory = result.rounds[0].directory
        assert len(read_json(directory / "decision.json")["verdicts"]) == n
        assert read_json(directory / "config.json")["config"]["count"] == n


@pytest.mark.parametrize("strategy", ["predicted", "random", "staged"])
def test_shortlists_are_audited_and_repeatable(strategy, harness, dev, selection):
    def run():
        return run_round(
            harness,
            dev,
            selection,
            HeuristicSearchProposer(),
            load_gate(),
            screening=Screening(strategy, 2, 42),
        )

    result = run()
    audit = read_json(result.directory / "screening.json")
    assert audit == read_json(run().directory / "screening.json")
    assert len(audit["kept"]) == 2
    assert audit["candidate_task_pairs"] < 5 * len(dev.tasks)
    assert {a.proposal_id for a in result.attempts} == set(audit["kept"])
    for verdict in result.decision.verdicts:
        if verdict.proposal_id not in audit["kept"]:
            assert verdict.stage == "screened_out" and not verdict.eligible
            assert verdict.dev_delta_pp is None and verdict.experiment_id is None
            assert verdict.proposal_id != result.decision.winner_proposal_id
    if strategy == "staged":
        first, second = audit["stages"]
        assert set(first["task_ids"]) < set(second["task_ids"]) < {t.id for t in dev.tasks}
        assert set(second["net_wins"]) == set(first["kept"])
    if strategy == "predicted":
        assert result.winner is not None
        assert audit["kept"] == [c.proposal.proposal_id for c in result.candidates[:2]]


def test_screening_rejects_non_dev_and_invalid_width(selection):
    with pytest.raises(ValueError, match="DEV"):
        screen(Screening("staged"), [], selection, [])
    with pytest.raises(ValueError):
        Screening("random", 0)


def test_interrupted_proposal_preserves_completed_round(
    harness, dev, selection, tmp_path, monkeypatch
):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    proposer = HeuristicSearchProposer()
    completed = run_round(harness, dev, selection, proposer, load_gate(), count=1)

    def interrupted(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(proposer, "propose", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        run_round(harness, dev, selection, proposer, load_gate(), count=1)
    assert len(list((tmp_path / "rounds").glob("*/config.json"))) == 2
    assert list((tmp_path / "rounds").glob("*/decision.json")) == [
        completed.directory / "decision.json"
    ]


def test_matched_budget_replay_matches_live_paired_net_wins(harness, dev, selection):
    from hel.evaluation.runner import evaluate

    ref = run_round(harness, dev, selection, HeuristicSearchProposer(), load_gate())
    base = evaluate(harness, dev)
    scores = {
        c.proposal.proposal_id: {
            row.task.id: int(row.score.success) - int(b.score.success)
            for row, b in zip(evaluate(c.harness, dev), base, strict=True)
        }
        for c in ref.candidates
    }
    n = len(dev.tasks)
    bridge = n - 2 * (n // 5)
    params = Screening("staged", 2, 7), ref.candidates, dev, base
    live = screen(*params, bridge_size=bridge)

    def replay(pid, keys):
        return sum(scores[pid][key] for key in keys)

    assert live == screen(*params, bridge_size=bridge, replay=replay)
    assert live[1]["candidate_task_pairs"] == 3 * n


def test_noise_cli_writes_report(harness, tmp_path):
    from hel.cli import main

    path = tmp_path / "aa.json"
    assert main(["eval", "noise", "--trials", "2", "--out", str(path)]) == 0
    report = read_json(path)
    assert len(report["trials"]) == 2 and report["false_constraint_rejection_rate"] == 0


def test_resume_round_trip_is_dev_only_and_scope_bound(
    harness, dev, selection, monkeypatch, tmp_path
):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))

    class Observed(HeuristicSearchProposer):
        def propose(self, context, count):
            self.seen = context.history
            return super().propose(context, count)

    proposer = Observed()

    def run(seed):
        return evolve(
            harness,
            dev,
            selection,
            proposer,
            load_gate(),
            max_rounds=1,
            screening=Screening("predicted", 1, seed),
            resume=True,
        )

    first = run(1)
    assert proposer.seen == []
    assert first.rounds[0].winner
    second = run(1)
    assert read_json(second.directory / "resume.json")["accepted"] == 1
    assert len(proposer.seen) == 1
    assert proposer.seen[0].dev_delta_pp > 0 and "DEV" in proposer.seen[0].outcome
    assert all(t not in proposer.seen[0].outcome for t in ("selected", "SELECTION", "held-out"))
    run(2)
    assert proposer.seen == []


def test_incomplete_budget_preserves_last_winner_and_stops_before_new_decision(
    harness, dev, selection, monkeypatch, tmp_path
):
    from hel.control.spend import active_ledger

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))

    class Metered(HeuristicSearchProposer):
        def propose(self, context, count):
            reservation = active_ledger().reserve("critic", 0.6)
            reservation.commit(0.6)
            return super().propose(context, count)

    result = evolve(harness, dev, selection, Metered(), load_gate(), budget_usd=1, count=1)
    assert result.incomplete_reason and len(result.rounds) == 1
    assert result.final.sha == result.rounds[0].winner.sha
    assert read_json(result.directory / "summary.json")["stop_reason"] == "budget_incomplete"
    assert read_json(result.directory / "spend.json")["spent_usd"] == 0.6
    assert len(list((tmp_path / "rounds").glob("*/decision.json"))) == 1
    assert len(list((tmp_path / "rounds").glob("*/incomplete.json"))) == 1
