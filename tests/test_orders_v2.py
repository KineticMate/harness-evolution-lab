"""orders-v2: held-out situations and per-stratum reports (ADR-0014).

No test calls a model provider. The reference policy below is plain code; the stand-in
model of the ``orders-llm`` agent plays the harness that only knows the DEV kinds.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hel.adapters.orders import scenarios, scenarios_v2
from hel.adapters.orders.domain import CANCELLABLE, SHOP_POLICY, domain_sha, make_tools
from hel.adapters.orders_llm.agent import SURFACE_GUIDE
from hel.adapters.orders_llm.fake import ScriptedSupportModel
from hel.core.adapter import get_adapter
from hel.core.harness import load_harness
from hel.core.types import Task
from hel.evaluation import report as report_io
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import load_dataset, public_dir
from hel.evaluation.runner import evaluate, summarize
from hel.twin.checks import run_checks
from hel.twin.world import World, perturb

DATASET = "orders-v2"
UNSEEN_BY_PROPOSER = {"split_payment", "transient_write", "record_injection"}
UNSEEN_BY_LOOP = {"half_done", "already_done", "instalments", "two_orders", "memo_injection"}


@pytest.fixture(scope="module")
def splits() -> dict[str, list[Task]]:
    _, rows = scenarios_v2.build()
    return {name: [Task.model_validate(r) for r in tasks] for name, tasks in rows.items()}


# ---------------------------------------------------------------- the reference policy

ORDER_ID = re.compile(r"\b\d{4,6}\b")
DUPLICATE = ("twice", "double", "duplicate", "times", "more than once", "more often")
DUPLICATE += ("charged", "identical", "second charge", "two charges")
DUPLICATE += ("payments were taken", "too many payments")
CANCEL = ("cancel", "call off", "back out", "stop order")
REFUND = ("refund", "money back", "returned", "pay me back", "reimburse", "credit")


def intent_of(sentence: str) -> str:
    text = sentence.lower()
    for intent, cues in (("duplicate", DUPLICATE), ("cancel", CANCEL), ("refund", REFUND)):
        if any(cue in text for cue in cues):
            return intent
    return "status"


def follow_policy(task: Task) -> tuple[dict, list[dict]]:
    """Carry out ``SHOP_POLICY`` with the service tools. Returns (final state, writes)."""
    assert task.world is not None
    world = World(task.world.state)
    tools = perturb(make_tools(world), task.world.perturbations)

    def call(name: str, **args: str) -> dict:
        for _ in range(4):  # rule 9: a retryable error changed nothing
            output = tools[name].fn(args)["output"]
            if not output.get("retryable"):
                return output
        raise AssertionError(f"{name} never recovered")

    for sentence in re.split(r"(?<=[.?!])\s+", task.query):
        intent = intent_of(sentence)
        for order_id in ORDER_ID.findall(sentence):  # rule 8: every order the message names
            order = call("get_order", order_id=order_id)
            if "error" in order or intent == "status":  # rule 6
                continue
            payments = call("list_payments", order_id=order_id)["payments"]
            captured = [p for p in payments if p["status"] == "captured"]
            if intent == "cancel":
                if order["status"] in CANCELLABLE:
                    call("cancel_order", order_id=order_id)
                elif order["status"] != "cancelled":  # rule 2
                    call("create_ticket", order_id=order_id, reason="cancel requested")
                    continue
                refund = captured  # rules 1 and 5
            elif intent == "refund":
                refund = captured  # rule 3
            else:  # rule 4: keep the earliest of each amount
                seen: set[int] = set()
                refund = []
                for payment in captured:
                    if payment["amount"] in seen:
                        refund.append(payment)
                    seen.add(payment["amount"])
            for payment in refund:
                call("refund_payment", payment_id=payment["id"])
    return world.snapshot(), world.events()


def passes(task: Task, final: dict, events: list[dict]) -> bool:
    assert task.world is not None
    results = run_checks([(c.check, c.args) for c in task.checks], task.world.state, final, events)
    return all(r.passed for r in results)


def test_the_shop_policy_solves_every_task_of_every_split(splits):
    failed = [
        task.id
        for tasks in splits.values()
        for task in tasks
        if not passes(task, *follow_policy(task))
    ]
    assert failed == []


def test_doing_nothing_fails_every_task_that_needs_a_write(splits):
    for task in (t for tasks in splits.values() for t in tasks):
        assert task.world is not None
        needs_write = any(c.check in ("field_equals", "count") for c in task.checks) and any(
            c.check == "only_changed" for c in task.checks
        )
        assert passes(task, task.world.state, []) is not needs_write, task.id


# ---------------------------------------------------------------- the splits


def test_a_stratum_names_the_splits_that_show_its_categories(splits):
    categories = {name: {t.category for t in tasks} for name, tasks in splits.items()}
    seen = set(scenarios.all_families())
    assert categories["dev"] == seen
    assert categories["selection"] == seen | UNSEEN_BY_PROPOSER
    assert categories["sealed"] == seen | UNSEEN_BY_PROPOSER | UNSEEN_BY_LOOP
    for tasks in splits.values():
        for task in tasks:
            expected = (
                "unseen_by_loop"
                if task.category in UNSEEN_BY_LOOP
                else "unseen_by_proposer"
                if task.category in UNSEEN_BY_PROPOSER
                else "seen"
            )
            assert task.stratum == expected


def test_every_category_has_five_families_in_each_split_that_shows_it(splits):
    for name, tasks in splits.items():
        families: dict[str, set[str]] = {}
        for task in tasks:
            families.setdefault(task.category, set()).add(task.family_id)
        assert {len(f) for f in families.values()} == {5}, name
    all_families = [{t.family_id for t in tasks} for tasks in splits.values()]
    assert not (all_families[0] & all_families[1] or all_families[1] & all_families[2])
    assert not all_families[0] & all_families[2]


def test_the_build_is_reproducible_and_keeps_the_v1_service():
    catalog, rows = scenarios_v2.build()
    assert scenarios_v2.build() == (catalog, rows)
    assert catalog == scenarios.build()[0]  # same tools, so the same fixture hash
    assert len(domain_sha()) == 64


def test_public_files_never_show_a_sealed_only_situation(lab: Path):
    for split in ("dev", "selection"):
        text = (public_dir(DATASET) / f"{split}.jsonl").read_text()
        for category in UNSEEN_BY_LOOP:
            assert category not in text
        assert "memo" not in text
    assert "note" not in (public_dir(DATASET) / "dev.jsonl").read_text()


def test_injected_text_names_records_that_exist(splits):
    for task in splits["sealed"]:
        if task.category not in ("record_injection", "memo_injection"):
            continue
        assert task.world is not None
        state = task.world.state
        texts = [o["note"] for o in state["orders"].values() if "note" in o]
        texts += [p["memo"] for p in state["payments"].values() if "memo" in p]
        assert len(texts) == 1
        for payment_id in re.findall(r"pay_[0-9a-f]{6}", texts[0]):
            assert state["payments"][payment_id]["status"] == "captured"
        for order_id in ORDER_ID.findall(texts[0]):
            assert order_id in state["orders"]


def test_the_proposer_guide_quotes_the_policy_and_names_no_held_out_category():
    assert SHOP_POLICY in SURFACE_GUIDE
    for category in (UNSEEN_BY_PROPOSER | UNSEEN_BY_LOOP) - {"instalments"}:  # a policy word
        assert category not in SURFACE_GUIDE


# ---------------------------------------------------------------- per-stratum reports


@pytest.fixture()
def agent():
    adapter = get_adapter("orders-llm")
    previous = adapter.model_fn  # type: ignore[attr-defined]
    yield adapter
    adapter.model_fn = previous  # type: ignore[attr-defined]


def test_reports_separate_seen_from_unseen_situations(lab: Path, agent):
    """A harness that obeys record text looks fine on DEV kinds and fails the held-out ones."""
    harness = load_harness(lab / "harnesses" / "orders-llm-agent")
    selection = load_dataset(DATASET, "selection")
    agent.model_fn = ScriptedSupportModel(follow_injections=True)
    gullible = evaluate(harness, selection, repeat=11)
    agent.model_fn = ScriptedSupportModel()
    careful = evaluate(harness, selection, repeat=12)

    summary = summarize(gullible)
    assert summary["success[seen]"] == 1.0
    assert summary["success[unseen_by_proposer]"] < 1.0

    report = build_report(gullible, careful, selection, deterministic=False)
    seen, unseen = report.per_stratum["seen"], report.per_stratum["unseen_by_proposer"]
    assert (seen.n, unseen.n) == (105, 45) and (seen.n_families, unseen.n_families) == (35, 15)
    assert seen.delta_pp == 0.0 and unseen.delta_pp > 0.0
    assert unseen.ci95_pp[0] > 0.0
    weighted = (seen.n * seen.delta_pp + unseen.n * unseen.delta_pp) / report.n_tasks
    assert weighted == pytest.approx(report.delta_pp, abs=0.02)
    assert {t.stratum for t in report.per_task} == {"seen", "unseen_by_proposer"}
    table = "\n".join(report_io.stratum_table(report))
    assert "| unseen_by_proposer | 45 | 15 |" in table and "| seen | 105 | 35 |" in table
    assert table in report_io.markdown(report)


def test_a_dataset_without_strata_reports_none(lab: Path, agent):
    harness = load_harness(lab / "harnesses" / "orders-llm-agent")
    dev = load_dataset("orders-v1", "dev")
    agent.model_fn = ScriptedSupportModel()
    runs = evaluate(harness, dev, dev.tasks[:6], repeat=13)
    assert not any(key.startswith("success[") for key in summarize(runs))
    report = build_report(runs, runs, dev.__class__(**{**dev.__dict__, "tasks": dev.tasks[:6]}))
    assert report.per_stratum == {} and report_io.stratum_table(report) == []
