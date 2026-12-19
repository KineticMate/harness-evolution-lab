"""Checks for the public WANDS aggregate verifier."""

from __future__ import annotations

import csv
import json
import runpy
import shutil
from pathlib import Path

import pytest

STUDY = Path(__file__).parents[1] / "docs/research/wands-intents"
CHECKS = runpy.run_path(str(STUDY / "verify.py"))


def _copy(tmp_path: Path) -> Path:
    result = tmp_path / "wands-intents"
    shutil.copytree(STUDY, result)
    return result


def test_public_wands_aggregates_are_consistent() -> None:
    curves = CHECKS["verify"](STUDY)
    labels = {
        "fixed": "Fixed",
        "current": "HEL Hybrid",
        "adaptive": "HEL Adaptive",
        "gear": "GEAR GEPA",
    }
    for path in (STUDY.parents[2] / "README.md", STUDY / "README.md"):
        lines = path.read_text().splitlines()
        for arm, name in labels.items():
            values = " | ".join(f"{n:g}" for n in curves[arm])
            assert f"| {name} | {values} |" in lines
    with (STUDY / "reviews.csv").open(newline="") as stream:
        reviews = list(csv.DictReader(stream))
    assert len(reviews) == 58 and len({r["sha"] for r in reviews}) == 22
    first = [r for r in reviews if r["arm"] == "current" and r["g"] == "1"]
    assert len(first) == 5
    assert {r["requests_losing_group"] for r in first} == {"10"}
    assert {r["net_validation"] for r in first} == {"4", "5"}


def test_public_wands_verifier_rejects_tampered_checkpoint(tmp_path: Path) -> None:
    copied = _copy(tmp_path)
    path = copied / "results.csv"
    text = path.read_text(encoding="utf-8")
    changed = text.replace(",current,60,25,0,11,", ",current,60,25,9,11,", 1)
    path.write_text(changed, encoding="utf-8")
    with pytest.raises(CHECKS["VerificationError"], match="matrix drift"):
        CHECKS["verify"](copied)


def test_paired_interval_is_recalculated(tmp_path: Path) -> None:
    copied = _copy(tmp_path)
    path = copied / "summary.json"
    summary = json.loads(path.read_text())
    summary["intervals"]["hybrid_g5_vs"]["ablation_g5"]["ci95_pp"][0] = 0.1
    path.write_text(json.dumps(summary))
    with pytest.raises(CHECKS["VerificationError"], match="paired interval drift"):
        CHECKS["verify"](copied)
