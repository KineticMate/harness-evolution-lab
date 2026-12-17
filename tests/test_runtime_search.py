"""The DEV search freezes decisions before the first independent outcome."""

import json
from pathlib import Path

import pytest

from hel.cli import main
from hel.core.util import read_json, write_json
from hel.evolution import runtime_search as search
from hel.runtime.trace import digest


@pytest.fixture(scope="module")
def proof(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("offline") / "trial"
    search.run(path)
    return path


def test_freeze_before_selection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    original = search.runtime_cases.cases
    path = tmp_path / "proof"
    checked = []

    def cases(split):
        assert split != "sealed"
        if split == "selection":
            frozen = read_json(path / "dev.json")
            checked.append(digest(frozen))
            assert len(frozen["generations"]) == 5
            for row in frozen["generations"]:
                assert row["metrics"]["run_count"] == len(frozen["dev_ids"])
        return original(split)

    monkeypatch.setattr(search.runtime_cases, "cases", cases)
    report = search.run(path)
    assert checked == [report["dev_sha256"]]


def test_budget_stop_preserves_partial_ledger(tmp_path: Path) -> None:
    path = tmp_path / "proof"
    n = len(search.runtime_cases.dev_cases())
    with pytest.raises(search.Exhausted):
        search.run(path, limit=n)
    evidence = read_json(path / "partial.json")
    assert evidence["spend"]["executions"] == n == len(evidence["rows"])
    assert evidence["decision"] == "NO_CHANGE"
    assert not (path / "release.json").exists()


def test_experiment_archive(proof: Path) -> None:
    report = read_json(proof / "summary.json")
    frozen = read_json(proof / "dev.json")
    assert report["release"]["decision"] == "NO_CHANGE"
    assert report["spend"]["usd"] == report["spend"]["sealed_queries"] == 0
    assert digest(frozen) == report["dev_sha256"]
    runs = read_json(proof / "runs.json")
    assert len(runs) == report["spend"]["executions"] == sum(report["spend"]["stages"].values())
    assert len({(r["configuration"], r["result"]["task_id"]) for r in runs}) == len(runs)
    archived = [item for row in frozen["generations"][1:] for item in row["archive"]]
    assert any(item["result"] == "screened_out" for item in archived)
    assert any(item["sha256"] == search.DRAFT_SHA for item in archived)
    assert all(digest(item["candidate"]) == item["sha256"] for item in archived)
    assert all(r["result"]["split"] in ("dev", "selection") for r in runs)
    record = read_json(proof / "release.json")["record"]
    if record:
        assert record["approval"] is None
        assert record["active_configuration_sha256"] == search.BASE_CONFIGURATION_SHA256


def test_cli_replay_and_tamper(
    proof: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import shutil

    path = tmp_path / "evidence"
    shutil.copytree(proof, path)
    assert main(["runtime", "audit-evolution", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == read_json(path / "summary.json")
    assert main(["runtime", "evolve", str(path)]) == 2
    rows = read_json(path / "runs.json")
    rows[0]["result"]["correct"] = not rows[0]["result"]["correct"]
    write_json(path / "runs.json", rows)
    with pytest.raises(ValueError, match="diverged"):
        search.audit(path)


def test_archived_primary_is_frozen_and_gate_is_closed(proof: Path) -> None:
    from hel.evolution.runtime_release import (
        EligibilityEvidence,
        ReviewerApproval,
        RuntimeReleaseError,
        approve,
        create,
    )

    release = read_json(proof / "release.json")
    dev = read_json(proof / "dev.json")
    selection = read_json(proof / "selection.json")
    record = release["record"]
    assert release["proposal_sha256"] == selection[dev["primary_generation"]]["sha256"]
    assert release["synthetic_drill"]["parent_bytes_restored"] is True
    evidence = EligibilityEvidence(**record["evidence"])
    with pytest.raises(RuntimeReleaseError, match="not eligible"):
        approve(
            create(evidence),
            ReviewerApproval(
                "test",
                evidence.candidate_sha256,
                digest(record["evidence"]),
                "APPROVE",
                "simulation only",
            ),
        )
    assert record["approval"] is None
