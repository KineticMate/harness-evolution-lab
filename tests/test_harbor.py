"""The Harbor bridge executes only vendored trusted solutions."""

from __future__ import annotations

import shutil

import pytest

from hel.adapters.harbor.runner import (
    TASK_ID,
    HarborPackError,
    load_hello_hitch_pack,
    run_trusted_solution,
)


def test_pinned_upstream_task_loads_with_source_digests():
    pack = load_hello_hitch_pack()
    assert pack.source_commit == "4c884898e880655312858e8be1d67b091ac8a52b"
    assert pack.task.task_id == TASK_ID
    assert pack.task.agent_timeout_sec == 300
    assert "answer.txt" in pack.task.instruction
    assert len(pack.task.source_files) == 4


def test_task_drift_is_refused_before_any_runtime_starts(tmp_path):
    original = load_hello_hitch_pack().root
    copied = tmp_path / "pack"
    shutil.copytree(original, copied)
    (copied / TASK_ID / "instruction.md").write_text("different", encoding="utf-8")
    with pytest.raises(HarborPackError, match="digest mismatch"):
        load_hello_hitch_pack(copied)


def test_provenance_drift_is_refused_before_any_runtime_starts(tmp_path):
    original = load_hello_hitch_pack().root
    copied = tmp_path / "pack"
    shutil.copytree(original, copied)
    (copied / "SOURCE.md").write_text("different", encoding="utf-8")
    with pytest.raises(HarborPackError, match="provenance digest mismatch"):
        load_hello_hitch_pack(copied)


@pytest.mark.parametrize("runtime", ["python", "shell"])
def test_two_trusted_runtimes_share_the_same_independent_verifier(runtime):
    run = run_trusted_solution(load_hello_hitch_pack(), TASK_ID, runtime)
    assert run.passed and run.raw_score == 1.0
    assert run.artifact_bytes == len(b"Hello, Hitch!\n")
    assert run.artifact_sha256
    assert run.stderr == ""
    assert run.execution_status == "completed"
    assert run.verifier_status == "completed"
    assert run.resource_limits["cpu"] == "enforced"
    assert run.resource_limits["address_space"].startswith(("enforced", "unsupported:"))


def test_unknown_task_and_runtime_are_refused():
    pack = load_hello_hitch_pack()
    with pytest.raises(HarborPackError, match="unknown task"):
        run_trusted_solution(pack, "other", "python")
    with pytest.raises(HarborPackError, match="unsupported"):
        run_trusted_solution(pack, TASK_ID, "node")  # type: ignore[arg-type]


def test_timeout_and_invalid_artifact_are_failed_without_running_an_untrusted_command(monkeypatch):
    import hel.adapters.harbor.runner as runner

    pack = load_hello_hitch_pack()
    monkeypatch.setattr(runner, "_solution_command", lambda _: ["/bin/sh", "-c", "sleep 3"])
    timed_out = run_trusted_solution(pack, TASK_ID, "shell")
    assert timed_out.execution_status == "timeout"
    assert not timed_out.passed and timed_out.raw_score == 0.0

    monkeypatch.setattr(runner, "_solution_command", lambda _: ["/usr/bin/true"])
    invalid = run_trusted_solution(pack, TASK_ID, "shell")
    assert invalid.execution_status == "completed"
    assert invalid.verifier_status == "completed"
    assert not invalid.passed and invalid.raw_score == 0.0


def test_host_verifier_errors_are_distinct_from_a_wrong_answer(monkeypatch):
    import hel.adapters.harbor.runner as runner

    monkeypatch.setattr(runner, "_VERIFIER", "raise RuntimeError('broken verifier')")
    result = run_trusted_solution(load_hello_hitch_pack(), TASK_ID, "python")
    assert result.verifier_status == "error"
    assert result.verifier_error and "verifier exit" in result.verifier_error


def test_file_size_limit_is_observable_and_blocks_an_oversized_artifact(monkeypatch):
    import sys

    import hel.adapters.harbor.runner as runner

    oversized = "from pathlib import Path; Path('answer.txt').write_bytes(b'x' * 5000)"
    monkeypatch.setattr(
        runner, "_solution_command", lambda _: [sys.executable, "-I", "-c", oversized]
    )
    result = run_trusted_solution(load_hello_hitch_pack(), TASK_ID, "python")
    if result.resource_limits["file_size"] == "enforced":
        assert result.exit_code != 0
    else:
        assert result.resource_limits["file_size"].startswith("unsupported:")
    assert not result.passed
