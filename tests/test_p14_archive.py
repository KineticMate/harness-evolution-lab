"""Recompute the archived study without either engine or another task execution."""

from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from hel.core.types import Task
from hel.core.util import canonical_json, read_json, read_jsonl, sha256_text
from hel.studies.gear_evaluator import DevEvaluator, Ranking
from hel.studies.gear_metrics import summarize

REPO = Path(__file__).resolve().parents[1]
ARCHIVE = REPO / "docs/research/p14-parity"
PIN = "e629e4e4269f053e198d5269a84b80547238ab15341c7048a1ef84c6aba3b180"


def test_recompute_paired_archive():
    manifest = read_json(ARCHIVE / "manifest.json")
    journal = read_json(ARCHIVE / "journal.json")
    summary = read_json(ARCHIVE / "summary.json")
    assert sha256_text(canonical_json(manifest)) == PIN == journal["runner_sha256"]
    assert summary["runner_sha256"] == PIN
    assert summary["protocol_sha256"] == manifest["protocol_sha256"]
    assert journal["status"] == "complete"
    assert journal["usd"] == summary["usd"] == journal["retries"] == 0
    assert 0 < summary["wall_seconds"] <= journal["wall_seconds"] <= 1800
    assert len(journal["attempts"]) == 4
    evaluator = DevEvaluator(REPO)
    tasks = [Task.model_validate(t) for t in read_jsonl(REPO / "datasets/search-v1/dev.jsonl")]
    blocks = []
    for attempt in journal["attempts"]:
        assert attempt["status"] == "complete"
        assert [b["stage"] for b in attempt["blocks"]] == ["baseline", "candidate"]
        for receipt in attempt["blocks"]:
            block = dict(receipt)
            assert block.pop("executions") == 117
            assert block["engine"] == attempt["engine"] and block["seed"] == attempt["seed"]
            stage = block["stage"]
            assert block["harness_sha256"] == manifest["harnesses"][stage]
            raw = read_jsonl(ARCHIVE / f"{stage}.jsonl")
            assert sha256_text(canonical_json(raw)) == block["rankings_sha256"]
            rows = tuple(Ranking.model_validate_json(canonical_json(r)) for r in raw)
            scores = evaluator.evaluate_block(block["harness_sha256"], rows)
            block["rows"] = [asdict(score) for score in scores]
            blocks.append(block)
    metrics = summarize(blocks, tasks)
    # The pinned reducer sums a frozenset of stages. Hash seeds can change
    # the last binary float bit. Check exact decimal receipts before normalizing.
    for engine, totals in metrics["totals"].items():
        units = sum(Decimal(str(b["cost_units"])) for b in blocks if b["engine"] == engine)
        assert units == Decimal(str(summary["totals"][engine]["cost_units"]))
        assert abs(totals["cost_units"] - float(units)) < 1e-12
        totals["cost_units"] = float(units)
    assert metrics == {k: summary[k] for k in metrics}
