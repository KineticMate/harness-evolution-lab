"""Offline fail-closed checks for the separately opted-in Docker trial."""

import inspect

import pytest

from hel.control.tool_runner import (
    RuntimeResult,
    ToolRunnerError,
    ToolRunnerRefused,
    reference_cases,
)
from hel.core.util import canonical_json, sha256_file
from scripts import run_tool_trial as trial


def test_default_denial_and_reviewed_digests(monkeypatch):
    with pytest.raises(ToolRunnerRefused, match="opt-in"):
        trial.experiment()
    parent = inspect.getsource(trial.reconcile_payment)
    with pytest.raises(ToolRunnerRefused, match="parent"):
        trial.proposals(parent + "\n")
    patches = trial.proposals(parent)
    assert len({patch.patch_sha256 for patch in patches}) == 2
    monkeypatch.setitem(trial.APPROVED, "split-regression", "0" * 64)
    with pytest.raises(ToolRunnerRefused, match="patch"):
        trial.experiment(approved=True)


def test_refuse_missing_image_before_any_container(monkeypatch):
    monkeypatch.setattr(trial.DockerRuntime, "supports_required_isolation", lambda _: (True, "ok"))
    monkeypatch.setattr(trial.DockerRuntime, "local_image_digest", lambda *_: None)
    with pytest.raises(ToolRunnerRefused, match="image"):
        trial.experiment(approved=True)


@pytest.mark.parametrize("fault", ["timeout", "tamper", "ambiguous", "interrupt"])
def test_failed_execution_also_restores_parent_and_discards_workspace(monkeypatch, fault):
    observed = []
    baseline = canonical_json([case.expected for case in reference_cases()]) + "\n"

    def run(self, image, arguments, folder, limits, name):
        target = folder / trial.TARGET
        observed.append((target, sha256_file(target)))
        if len(observed) == 2:
            if fault == "timeout":
                return RuntimeResult(137, b"", b"", "wall_timeout")
            if fault == "interrupt":
                raise KeyboardInterrupt
            if fault == "tamper":
                trial.stage(target, "unexpected")
            if fault == "ambiguous":
                return RuntimeResult(0, b"[{}, {}, {}]\n", b"", "completed")
        return RuntimeResult(0, baseline.encode(), b"", "completed")

    monkeypatch.setattr(trial.DockerRuntime, "supports_required_isolation", lambda _: (True, "ok"))
    monkeypatch.setattr(trial.DockerRuntime, "local_image_digest", lambda _, image: image)
    monkeypatch.setattr(trial.DockerRuntime, "_run_container", run)
    monkeypatch.setattr(trial, "verify", lambda *_: True)
    with pytest.raises(KeyboardInterrupt if fault == "interrupt" else ToolRunnerError):
        trial.experiment(approved=True)
    assert len(observed) == 3
    assert observed[0] == observed[2] and observed[0][1] == trial.PARENT
    assert observed[1][1] != trial.PARENT
    assert not observed[0][0].parent.parent.exists()
