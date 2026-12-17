"""Sandbox smoke test. Never runs a study or uses challenge scores."""

import os
import sys
from pathlib import Path

import pytest

from hel.core.types import Task
from scripts.p14c_lab import LazyLab
from scripts.run_p14c import ENGINES, freeze


@pytest.mark.skipif(sys.platform != "darwin" or not os.getenv("P14_GEAR_ROOT"), reason="local GEAR")
def test_four_arms_charge_only_executed_tasks(tmp_path, monkeypatch):
    _, _, code, _ = freeze(Path(os.environ["P14_GEAR_ROOT"]), tmp_path)
    assert not list(code.rglob("*fresh*"))
    tasks = [
        Task(
            id=f"mock.{i}",
            family_id=f"mock/{i // 2}",
            category=("negative_constraint", "vocabulary", "broad_intent")[(i // 2) % 3],
            split="dev",
            dataset_version="mock",
            query=("qwerty paper", "paper clips without metal", "shipping tape rolls")[i % 3],
            relevant_groups=[["p001" if i % 2 else "p096"]],
        )
        for i in range(18)
    ]
    for arm in ENGINES:
        folder = tmp_path / arm
        monkeypatch.setenv("HEL_ARTIFACTS", str(folder / "store"))
        lab = LazyLab(arm, 17, tasks, folder)
        lab.search(code, tmp_path / f"{arm}-worker")
        assert len(lab.history) == 16
        assert sum(lab.executions) == sum(len(b["scores"]) for b in lab.blocks.values())
        assert all(len(lab.blocks[k]["scores"]) == 18 for k in lab.champions)
        if arm in ("hel", "random"):
            assert lab.executions == [18] + [54] * 5
        if arm == "hybrid":
            assert lab.executions == [18] + [36] * 5
