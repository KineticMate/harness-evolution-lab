import pytest

from hel.control.policy import load_gate
from hel.evaluation.datasets import load_dataset
from hel.studies.p6_search_v2 import (
    DEV_TASKS,
    STRATEGIES,
    TASK_BUDGET,
    frozen_dev,
    preregister,
    protocol,
)


def test_frozen_protocol_is_written_once_and_declares_equal_dev_budget(harness, tmp_path):
    dev = load_dataset("search-v2", "dev")
    selection = load_dataset("search-v2", "selection")
    frozen = frozen_dev(dev)
    data = protocol(harness, frozen, selection, load_gate())
    path = preregister(tmp_path / "study", data)
    assert frozen.split == "dev" and len(frozen.tasks) == DEV_TASKS
    assert len(data["dev"]["task_ids"]) == DEV_TASKS
    assert "sealed" in data["holdout_rule"] and "human approval" in data["holdout_rule"]
    assert path.is_file()
    with pytest.raises(FileExistsError):
        preregister(tmp_path / "study", data)
    # 168 tasks permits a 3N budget for every frozen strategy configuration.
    n = len(frozen.tasks)
    staged = 5 * (n // 5) + 3 * (102 - n // 5) - 2 * 102 + 2 * n
    assert 3 * n == staged == TASK_BUDGET
    assert [(s.name, s.candidates, s.keep) for s in STRATEGIES] == [
        ("full", 3, 3),
        ("predicted", 5, 3),
        ("random", 5, 3),
        ("staged", 5, 2),
    ]
