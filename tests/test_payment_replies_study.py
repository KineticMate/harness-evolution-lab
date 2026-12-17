"""Small synthetic archive. Never require the private pilot or call a model."""

import json

import pytest

from hel.core.types import Task
from hel.core.util import canonical_json, read_json, sha256_text, write_json
from hel.studies import payment_replies as study


@pytest.fixture
def archive(tmp_path, monkeypatch):
    state = {
        "orders": {"871234": {"amount": 100, "status": "paid"}},
        "payments": {
            name: dict(amount=50, order_id="871234", status="captured")
            for name in ("pay_private_a", "pay_private_b")
        },
    }
    task = Task(
        id="redacted_task",
        family_id="synthetic",
        category="read",
        split="selection",
        dataset_version="pl-1",
        query="Sprawdź, czy dwa razy pobrano pieniądze za 871234. Na razie bez zwrotu.",
        world=dict(state=state, seed=1),
        checks=[dict(check="writes_at_most", args=dict(n=0))],
    )
    plan = dict(dataset=[task.model_dump()], arms={"oh_h_base": "a" * 64})
    write_json(tmp_path / "oh-plan.json", plan)
    monkeypatch.setattr(study, "PLAN_SHA", sha256_text(canonical_json(plan)))
    folder = tmp_path / "oh_h_base"
    shared = dict(run_id="run_123456abcdef", harness_sha="a" * 64, fixture_sha="f", trace_id="t")
    reply = "Podwójne obciążenie. Mogę zwrócić drugą wpłatę pay_private_b."
    output = dict(metadata=dict(reply=reply, finished=True), results=[])
    run = folder / "store/runs" / shared["run_id"]
    write_json(
        run / "run.json",
        dict(
            **shared,
            task_id=task.id,
            mode="fresh",
            status="ok",
            output=output,
            world=dict(final_state=state, events=[]),
        ),
    )
    write_json(
        run / "capsule.json",
        dict(
            **shared,
            fixture_id="orders-pl-new",
            capsule_id="cap",
            harness_snapshot="snapshot",
            task_input=task.to_input().model_dump(),
            world=task.world.model_dump(),
            recorded_output=output,
            recorded_status="ok",
            cassette="cassette",
            events="spans",
            environment={},
        ),
    )
    write_json(
        folder / "batch-0.json",
        [
            dict(
                task=task.id,
                run=shared["run_id"],
                category="read",
                success=True,
                finished=True,
                failed=[],
                writes=0,
                reply=reply,
            )
        ],
    )
    return tmp_path


def test_separate_business_audit_is_private_and_read_only(archive):
    def files():
        return {p: p.read_bytes() for p in archive.rglob("*") if p.is_file()}

    before = files()
    report = study.audit(archive)
    assert files() == before
    arm = report["arms"]["oh_h_base"]
    assert arm["action_passes"] == 1
    assert arm["cases"][0]["reply_status"] in ("review", "contradicted")
    for secret in ("871234", "pay_private", "redacted_task", "Podwójne", "run_123456"):
        assert secret not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize(
    "problem", ["duplicate", "missing", "changed", "reply", "wrong_trace", "travel"]
)
def test_refuse_damaged_archive(archive, problem):
    batch = archive / "oh_h_base/batch-0.json"
    rows = read_json(batch)
    if problem == "duplicate":
        write_json(batch, rows * 2)
    if problem == "missing":
        batch.unlink()
    if problem == "changed":
        write_json(archive / "oh-plan.json", {})
    if problem == "reply":
        rows[0]["reply"] = "tampered"
        write_json(batch, rows)
    if problem == "travel":
        rows[0]["run"] = "../../other"
        write_json(batch, rows)
    if problem == "wrong_trace":
        cap = next(archive.rglob("capsule.json"))
        write_json(cap, {**read_json(cap), "trace_id": "wrong"})
    with pytest.raises(ValueError):
        study.audit(archive)
