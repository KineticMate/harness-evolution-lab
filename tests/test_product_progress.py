"""Integration boundaries between CLI, DEV-only progress and the ordinary gates."""

import pytest

from hel.cli import _proposer, main
from hel.control.policy import load_gate
from hel.core.util import read_json
from hel.evolution.progress import ProgressWindow
from hel.evolution.round import evolve
from hel.evolution.screening import Screening


def test_window_counts_small_improvements_and_drops_old_ones():
    progress = ProgressWindow(2, 1)
    assert not progress.observe(0.7)
    assert not progress.observe(0.3)
    assert progress.observe(0.6)
    assert not progress.observe(2)
    assert progress.observe(-2)
    with pytest.raises(ValueError):
        progress.observe(float("nan"))
    with pytest.raises(ValueError):
        ProgressWindow(1, float("nan"))


def test_adaptive_product_evolution_reuses_gates(harness, dev, selection):
    outcome = evolve(
        harness,
        dev,
        selection,
        _proposer("search", "evidence-ranked"),
        load_gate(),
        screening=Screening("adaptive", keep=1, seed=71),
        tie_pairs=18,
        patience=1,
        min_progress_pp=100,
        count=3,
        max_rounds=3,
    )
    summary = read_json(outcome.directory / "summary.json")
    assert len(outcome.rounds) == 1
    assert summary["stop_reason"] == "low_dev_progress"
    assert summary["screening"]["tie_pairs"] == 18
    first = outcome.rounds[0]
    assert len(first.candidates) == 3
    audit = read_json(first.directory / "screening.json")
    assert audit["strategy"] == "adaptive" and audit["candidate_task_pairs"] <= 216
    assert len(first.dev_reports) <= 1 and set(first.dev_reports) == set(audit["kept"])
    assert set(first.selection_reports) <= set(first.dev_reports)
    assert len(read_json(outcome.directory / "progress.json")["dev_gains_pp"]) == 1


@pytest.mark.parametrize(
    "flags,match",
    [
        (["--tie-pairs", "2"], "tie-pairs"),
        (["--min-progress-pp", "nan"], "min-progress"),
        (["--strategy", "adaptive", "--objective", "cost"], "non-quality"),
    ],
)
def test_command_rejects_mismatched_policy(flags, match):
    with pytest.raises(SystemExit, match=match):
        main(["evolve", *flags])


def test_cli_exposes_dev_probe_for_search(capsys, monkeypatch):
    from hel.evolution import round as rounds

    evaluate = rounds.evaluate_repeats
    splits = []

    def dev_only(harness, data):
        splits.append(data.split)
        return evaluate(harness, data)

    monkeypatch.setattr(rounds, "evaluate_repeats", dev_only)
    assert (
        main(
            [
                "evolve",
                "--strategy",
                "adaptive",
                "--keep",
                "1",
                "--tie-pairs",
                "18",
                "--proposer",
                "evidence-ranked",
                "--candidates",
                "3",
                "--probe-dev",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "DEV  " in output and "NO_CHANGE" in output
    assert len(splits) >= 2 and set(splits) == {"dev"}
