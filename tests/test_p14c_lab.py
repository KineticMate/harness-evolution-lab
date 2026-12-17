import pytest

from hel.core.types import Task
from scripts.p14c_lab import LazyLab


def _tasks():
    return [
        Task(
            id=f"mock.{index}",
            family_id=f"family/{index // 2}",
            category="vocabulary",
            split="dev",
            dataset_version="test",
            query="paper clips" if index % 2 else "cardboard box",
            relevant_groups=[["p096"]],
        )
        for index in range(6)
    ]


def test_scores_execute_a_task_once_per_candidate(tmp_path, monkeypatch):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    lab = LazyLab("hybrid", 1, _tasks(), tmp_path)
    assert lab.executions[0] == 6
    first = lab.scores("base", ["mock.0", "mock.1"])
    second = lab.scores("base", ["mock.1", "mock.2"])
    assert set(first) == {"mock.0", "mock.1"}
    assert set(second) == {"mock.1", "mock.2"}
    assert lab.executions[0] == 6


def test_new_candidate_is_lazy_and_complete_builds_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    lab = LazyLab("hybrid", 1, _tasks(), tmp_path)
    lab.scores("base", list(lab.families))
    action = next(iter(lab.options("base")))
    lab.create(1, "base", "candidate", action)
    assert lab.blocks["candidate"] == {}
    lab.scores("candidate", ["mock.0", "mock.1"])
    assert lab.executions[1] == 2
    lab.complete("candidate")
    assert lab.executions[1] == 6
    assert lab.packs["candidate"].harness_sha == lab.harnesses["candidate"].sha
    with pytest.raises(ValueError):
        lab.create(1, "base", "candidate", action)
