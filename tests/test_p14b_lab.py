"""Integration with made-up tasks only. No official experiment budget is used."""

import os
import sys
from pathlib import Path

import pytest

from hel.core.types import Task
from hel.core.util import read_json
from hel.evaluation.datasets import load_dataset
from scripts.p14b_fresh import build
from scripts.p14b_lab import ARMS, CATALOG_DIR, Lab, stage
from scripts.run_p14b import validate_sets


def invented():
    return [
        Task(
            id=f"mock.{i}",
            family_id=f"mock/{i // 2}",
            category=["negative_constraint", "vocabulary", "broad_intent"][i % 3],
            split="dev",
            dataset_version="mock",
            query=["qwerty paper", "paper clips without metal", "shipping tape rolls"][i % 3],
            relevant_groups=[["p001" if i % 2 else "p096"]],
        )
        for i in range(12)
    ]


def test_new_labels_and_queries_are_disjoint():
    train = load_dataset("search-v1", "dev").tasks
    fresh = build(read_json(CATALOG_DIR / "catalog.json"))
    validate_sets(train, fresh)
    fresh[0] = fresh[0].model_copy(update={"query": train[0].query})
    with pytest.raises(ValueError):
        validate_sets(train, fresh)


def test_no_out_of_scope_feedback_or_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    tasks = invented()
    lab = Lab("gear", 7, tasks, tmp_path)
    with pytest.raises(ValueError):
        lab.handle("evidence", ["base"])
    with pytest.raises(KeyError):
        lab.scores("base", ["unseen"])
    with pytest.raises(ValueError):
        lab.create(2, "base", "x", "constraint-filter")
    with pytest.raises(ValueError):
        lab.finish(1, "base")


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.getenv("P14_GEAR_ROOT"),
    reason="optional macOS integration against pinned GEAR",
)
def test_independent_controllers_can_diverge(tmp_path, monkeypatch):
    code = stage(Path(os.environ["P14_GEAR_ROOT"]), tmp_path)
    assert not list(code.rglob("*fresh*"))
    assert not (code / "hel/adapters/search/index.py").exists()
    assert not (code / "scripts/p14b_eval.py").exists()
    paths = []
    for arm in ARMS:
        dst = tmp_path / arm
        monkeypatch.setenv("HEL_ARTIFACTS", str(dst / "store"))
        lab = Lab(arm, 17, invented(), dst)
        leaders = lab.search(code, tmp_path / f"{arm}-worker")
        assert len(leaders) == 6
        assert len(lab.seen) == 16
        assert all(r["action"] in r["available"] for r in lab.history[1:])
        assert all(
            set(block["scores"]) == {t.id for t in invented()} for block in lab.blocks.values()
        )
        paths.append(tuple(r["policy_sha256"] for r in lab.history))
    assert len(set(paths)) == 3
