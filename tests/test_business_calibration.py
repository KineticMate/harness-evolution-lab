import json
import shutil
from pathlib import Path

import pytest

from hel.core.types import RunRecord, Task
from hel.core.util import write_json
from hel.dashboard.site import build
from hel.evaluation.business import joint_outcome
from hel.evaluation.scorers import score_run
from hel.studies.business_calibration import calibrate

SAMPLES = Path(__file__).parent / "fixtures/payment-v2"


def test_calibration_and_read_only_dashboard(tmp_path):
    report = calibrate(SAMPLES)
    assert report["dev"]["conflicts"] == [20]
    assert report["selection"]["conflicts"] == [5]
    assert report["selection"]["false_support"] == 0
    assert not report["selection"]["meets_thresholds"]
    store = tmp_path / "store"
    out = tmp_path / "dashboard"
    report["private"] = "do not export"
    write_json(store / "business-calibration.json", report)
    build(store, out)
    text = (out / "index.html").read_text()
    assert "14.3%" in text and "do not export" not in text
    report["selection"]["matrix"]["supported"]["supported"] = "private payload"
    write_json(store / "business-calibration.json", report)
    build(store, out)
    assert "Invalid payment calibration" in (out / "index.html").read_text()
    assert "private payload" not in (out / "index.html").read_text()


def test_calibration_refuses_input_drift(tmp_path):
    shutil.copytree(SAMPLES, tmp_path / "copy")
    (tmp_path / "copy/dev-a.json").write_text(json.dumps([]))
    with pytest.raises(ValueError, match="changed"):
        calibrate(tmp_path / "copy")


def test_joint_requires_action_and_review_and_rejects_bad_mutations():
    state = {
        "orders": {"1515": {"amount": 100}},
        "payments": {"p": {"order_id": "1515", "status": "captured", "amount": 70}},
    }
    task = Task(
        id="t",
        family_id="f",
        category="read",
        split="dev",
        dataset_version="1",
        query="Status 1515?",
        critical=True,
        world=dict(seed=0, state=state),
        checks=[dict(check="writes_at_most", args=dict(n=0))],
    )

    def run(text, writes=0):
        return RunRecord(
            run_id="r",
            trace_id="x",
            task_id="t",
            harness_sha="a",
            fixture_sha="f",
            mode="fresh",
            status="ok",
            output=dict(results=[], metadata=dict(finished=True, reply=text)),
            world=dict(final_state=state, events=[{}] * writes),
        )

    good = run("Pobrano 70.")
    assert not joint_outcome(task, good).success
    assert joint_outcome(task, good, reviewed=True).success
    assert not joint_outcome(task, run("Pobrano 70.", 1), reviewed=True).success
    for mutation in [
        "Pobrano 700.",
        "Pobrano 70 EUR.",
        "Zwrócono 70.",
        "Chyba pobrano 70.",
        "Pobrano 70. Zwrócono 30.",
    ]:
        bad = run(mutation)
        assert score_run(task, bad).success
        assert not joint_outcome(task, bad, reviewed=True).success

    # Feed the secondary binary outcome through the real paired report and gate.
    # Preserve the historical score and its separate action-only recall.
    from hel.control.policy import load_gate
    from hel.core.types import ScoredRun
    from hel.evaluation.compare import build_report
    from hel.evaluation.datasets import Dataset
    from hel.evolution.selection import paired_decision

    def secondary(record):
        outcome = joint_outcome(task, record, reviewed=True)
        score = score_run(task, record).model_copy(update={"success": outcome.success})
        return ScoredRun(task=task, run=record, score=score)

    dataset = Dataset("payment-joint-v2", "1", "dev", "synthetic", SAMPLES, [task])
    report = build_report([secondary(good)], [secondary(bad)], dataset)
    assert report.critical_regressions == [task.id]
    decision, reasons = paired_decision(report, load_gate().selection)
    assert decision == "REJECTED"
    assert "1 critical tasks regressed" in reasons
