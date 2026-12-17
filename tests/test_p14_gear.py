from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.p14_gear import GEAR_REVISION, run
from scripts.p14_runtime import stage_sources

pytestmark = pytest.mark.skipif(
    not os.environ.get("P14_GEAR_ROOT"),
    reason="set P14_GEAR_ROOT to run optional pinned-upstream adapter tests",
)


@pytest.fixture
def staged_gear(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Mirror the controller's verified, process-local upstream staging."""
    gear = Path(os.environ["P14_GEAR_ROOT"]).resolve()
    code = tmp_path / "code"
    stage_sources(gear, GEAR_REVISION, code)
    previous = {
        name: value
        for name, value in sys.modules.items()
        if name == "gear" or name.startswith("gear.")
    }
    for name in previous:
        del sys.modules[name]
    monkeypatch.syspath_prepend(str(code))
    try:
        yield
    finally:
        for name in tuple(sys.modules):
            if name == "gear" or name.startswith("gear."):
                del sys.modules[name]
        sys.modules.update(previous)


def test_p14_gear_runs_real_upstream_random_search_with_structural_stub(staged_gear: None) -> None:
    calls: list[str] = []

    def evaluate(stage: str) -> dict[str, bool]:
        calls.append(stage)
        return {"alpha.1": True, "beta.1": True, "beta.2": False}

    result = run(11, ["alpha.1", "beta.1", "beta.2"], evaluate)

    assert calls == ["baseline", "candidate"]
    assert result["upstream_revision"] == GEAR_REVISION
    assert result["task_count"] == 3
    assert result["callback_order"] == ["baseline", "candidate"]
    assert result["receipt_counts"] == {"baseline": 2, "candidate": 2}
    assert result["baseline_blocks"] == result["candidate_blocks"] == 1
    assert "generate_candidate" in result["operation_kinds"]


def test_p14_gear_rejects_incomplete_callback_receipt(staged_gear: None) -> None:
    def evaluate(_: str) -> dict[str, bool]:
        return {"alpha.1": True}

    with pytest.raises(ValueError, match="every task exactly once"):
        run(11, ["alpha.1", "beta.1"], evaluate)
