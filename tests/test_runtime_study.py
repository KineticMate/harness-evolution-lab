"""Public CLI and replay boundaries for the local runtime evidence directory."""

import json
from pathlib import Path

import pytest

from hel.cli import main
from hel.core.util import read_json, write_json
from hel.runtime import handoff, study
from hel.runtime.interactions import outcome


def test_reconciliation_precedes_completion() -> None:
    trace = handoff.record()
    assert outcome(trace) == "verified"
    trace.result["reconciliation_required"] = True
    assert outcome(trace) == "escalated"
    trace.result["reconciliation_required"] = False
    trace.result["verification"] = None
    assert outcome(trace) == "rejected"


def test_study_roundtrip_and_overwrite_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "proof"
    assert main(["runtime", "study", str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert main(["runtime", "audit", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert main(["runtime", "study", str(path)]) == 2
    assert study.audit(path) == report
    for filename in study.FILES:
        file = path / filename
        saved = file.read_bytes()
        file.write_text("{}")
        with pytest.raises(ValueError):
            study.audit(path)
        file.write_bytes(saved)


def test_relabelled_result_fails_recomputation(tmp_path: Path) -> None:
    path = tmp_path / "proof"
    study.run(path)
    report = read_json(path / "interactions.json")
    report["metrics"]["invented"] = 1
    write_json(path / "interactions.json", report)
    write_json(path / "index.json", study._index(path))
    with pytest.raises(ValueError, match="interaction replay mismatch"):
        study.audit(path)


def test_swapped_valid_recording_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "proof"
    study.run(path)
    (path / "ok.json").write_bytes((path / "false_ack.json").read_bytes())
    write_json(path / "index.json", study._index(path))
    with pytest.raises(ValueError, match="unexpected handoff trace"):
        study.audit(path)


@pytest.mark.parametrize("filename", ["skills.json", "workflow.json"])
def test_resealed_study_is_recomputed(tmp_path: Path, filename: str) -> None:
    from hel.runtime.trace import digest

    path = tmp_path / "proof"
    study.run(path)
    report = read_json(path / filename)
    report.pop("sha256")
    report["release"] = "approved"
    report["sha256"] = digest(report)
    write_json(path / filename, report)
    write_json(path / "index.json", study._index(path))
    with pytest.raises(ValueError):
        study.audit(path)


def test_duplicate_deliveries_link_only_lost_ack_to_review(tmp_path: Path) -> None:
    from hel.runtime.interactions import exercise

    result = exercise(tmp_path)
    assert result["metrics"] == {
        "decisions": {"ok": "verified", "false_ack": "rejected", "lost_ack": "escalated"},
        "inbound_attempts": 6,
        "runtime_runs": 3,
        "stub_messages": 3,
        "simulated_writes": 2,
        "review_events": 1,
        "executed_proposals": 0,
    }
    proposal = result["review"]["proposal"]
    assert proposal["status"] == "active"
    (evidence,) = proposal["evidence"]
    assert evidence["evidence_uri"] == "lost_ack.json"
    assert evidence["evidence_sha256"] == read_json(tmp_path / "lost_ack.json")["sha256"]
    assert all("1001" not in row["message"] for row in result["rows"])
