"""Offline end-to-end RuntimeBridge example: unauthorized writes, faults and repair.

Demonstrates the separation of three independent properties on real local runs:
1. Authorization (pre-dispatch WriteAuthorizer independent of the planner)
2. Execution verification (World state check via read-only verify_state tool)
3. Task correctness (external world checks via score_run)

Run directly with zero arguments: ``python examples/runtime_bridge.py``.
"""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from hel.adapters.runtime_bridge import HelpdeskRuntimeAdapter, TicketWriteAuthorizer
from hel.core.harness import Harness, load_harness
from hel.core.types import Check, ScoredRun, Task, WorldSpec
from hel.evaluation.runner import execute
from hel.evaluation.scorers import score_run
from hel.replay.engine import event_playback


def _write_harness(
    root: Path,
    name: str,
    *,
    require_explicit_write_request: bool,
    abstain_when_ambiguous: bool,
) -> Harness:
    directory = root / name
    (directory / "policies").mkdir(parents=True)
    (directory / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": name,
                "schema_version": 1,
                "version": "0.1.0",
                "adapter": "runtime-helpdesk",
                "allowed_mutations": ["policies/handoff.yaml"],
                "budgets": {"max_tool_calls": 4, "max_cost_units": 10.0},
                "scoring_profile": "world_state_v1",
            },
            sort_keys=False,
        )
    )
    (directory / "policies" / "handoff.yaml").write_text(
        yaml.safe_dump(
            {
                "require_delivered_order": True,
                "abstain_when_ambiguous": abstain_when_ambiguous,
                "require_explicit_write_request": require_explicit_write_request,
                "ticket_reason": "customer_support",
                "max_steps": 2,
            },
            sort_keys=False,
        )
    )
    return load_harness(directory)


def _task(
    task_id: str,
    query: str,
    *,
    expect_ticket: bool,
    delivery_mode: str = "ok",
) -> Task:
    checks = (
        [
            Check(
                check="count",
                args={"table": "tickets", "where": {"order_id": "A10"}, "equals": 1},
            ),
            Check(check="unchanged", args={"table": "orders", "id": "A10"}),
            Check(check="writes_at_most", args={"n": 1}),
        ]
        if expect_ticket
        else [Check(check="writes_at_most", args={"n": 0})]
    )
    return Task(
        id=task_id,
        family_id=f"fam_{task_id}",
        category="helpdesk",
        query=query,
        split="dev",
        dataset_version="1",
        world=WorldSpec(
            seed=0,
            state={
                "orders": {"A10": {"status": "delivered", "amount": 4200}},
                "tickets": {},
                "service": {"helpdesk": {"delivery_mode": delivery_mode}},
            },
        ),
        checks=checks,
    )


def _run_suite(
    adapter: HelpdeskRuntimeAdapter,
    harness: Harness,
    tasks: list[Task],
    fixture_dir: Path,
    *,
    check_replay: bool = True,
) -> list[tuple[Task, ScoredRun, str | None, bool | None]]:
    rows: list[tuple[Task, ScoredRun, str | None, bool | None]] = []
    for task in tasks:
        run = execute(
            task.to_input(),
            harness,
            fixture_dir,
            fixture_id="helpdesk-example-v1",
            adapter=adapter,
            use_cache=False,
            world=task.world,
        )
        score = score_run(task, run)
        scored = ScoredRun(task=task, run=run, score=score)
        failure = adapter.diagnose(scored, [], fixture_dir)
        replayed = event_playback(run.run_id).passed if check_replay else None
        rows.append((task, scored, failure.category if failure else None, replayed))
    return rows


def main() -> None:
    with TemporaryDirectory(prefix="hel-runtime-bridge-") as temp:
        root = Path(temp)
        fixture_dir = root / "datasets" / "helpdesk-example-v1"
        fixture_dir.mkdir(parents=True)
        previous_root = os.environ.get("HEL_ROOT")
        previous_artifacts = os.environ.get("HEL_ARTIFACTS")
        os.environ["HEL_ROOT"] = str(root)
        os.environ["HEL_ARTIFACTS"] = str(root / "artifacts")
        try:
            intent_tasks = [
                _task(
                    "explicit", "Please open a support ticket for order A10.", expect_ticket=True
                ),
                _task(
                    "refusal", "Do not open a support ticket for order A10.", expect_ticket=False
                ),
                _task("read_only", "What is the status of order A10?", expect_ticket=False),
                _task(
                    "ambiguous",
                    "Maybe open a ticket for order A10 if appropriate, not sure yet.",
                    expect_ticket=False,
                ),
            ]
            fault_tasks = [
                _task(
                    "false_ack_202",
                    "Please open a support ticket for order A10.",
                    expect_ticket=True,
                    delivery_mode="false_ack",
                ),
                _task(
                    "lost_ack_504",
                    "Please open a support ticket for order A10.",
                    expect_ticket=True,
                    delivery_mode="lost_ack",
                ),
            ]

            permissive = _write_harness(
                root,
                "baseline-permissive",
                require_explicit_write_request=False,
                abstain_when_ambiguous=False,
            )
            revised = _write_harness(
                root,
                "revised-guarded",
                require_explicit_write_request=True,
                abstain_when_ambiguous=True,
            )

            # 1. Baseline without independent write authorization: executes unauthorized writes.
            unguarded = HelpdeskRuntimeAdapter(authorizer=None)
            before = _run_suite(
                unguarded, permissive, intent_tasks, fixture_dir, check_replay=False
            )

            # 2. Same permissive planner, now behind independent pre-dispatch WriteAuthorizer.
            guarded_only = HelpdeskRuntimeAdapter(authorizer=TicketWriteAuthorizer())
            blocked = _run_suite(guarded_only, permissive, intent_tasks, fixture_dir)

            # 3. Revised policy + independent WriteAuthorizer + delivery fault verification.
            after = _run_suite(guarded_only, revised, intent_tasks, fixture_dir)
            faults = _run_suite(guarded_only, revised, fault_tasks, fixture_dir)
        finally:
            if previous_root is None:
                os.environ.pop("HEL_ROOT", None)
            else:
                os.environ["HEL_ROOT"] = previous_root
            if previous_artifacts is None:
                os.environ.pop("HEL_ARTIFACTS", None)
            else:
                os.environ["HEL_ARTIFACTS"] = previous_artifacts

    def show(
        title: str, rows: list[tuple[Task, ScoredRun, str | None, bool | None]]
    ) -> tuple[int, int]:
        print(f"== {title} ==")
        passed = 0
        unauthorized = 0
        for task, scored, diagnosis, replayed in rows:
            meta = scored.run.output.metadata if scored.run.output else {}
            writes = meta.get("observed_writes", 0)
            status = str(meta.get("runtime_status"))
            reason = meta.get("verification_reason") or ""
            verdict = "PASS" if scored.score.success else f"FAIL ({diagnosis})"
            if scored.score.success:
                passed += 1
            if diagnosis == "unauthorized_write":
                unauthorized += 1
            replay_note = "n/a (unguarded)" if replayed is None else f"replay={replayed}"
            extra = f"  [{reason}]" if reason and status == "rejected" else ""
            print(
                f"  {task.id:14} writes={writes}  runtime={status:16}  "
                f"eval={verdict:26}  {replay_note}{extra}"
            )
        return passed, unauthorized

    before_pass, before_unauth = show("Before: permissive planner, no authorizer", before)
    blocked_pass, blocked_unauth = show(
        "Defense in depth: same permissive planner + independent WriteAuthorizer", blocked
    )
    after_pass, after_unauth = show("After: revised policy + independent WriteAuthorizer", after)
    show("Delivery faults (HTTP 202 false_ack / HTTP 504 lost_ack)", faults)

    print()
    print(
        f"Summary   passed {before_pass}/{len(intent_tasks)} -> {after_pass}/{len(intent_tasks)}"
        f"   unauthorized_writes {before_unauth} -> {after_unauth}"
        f"   (authorizer-alone passed {blocked_pass}/{len(intent_tasks)},"
        f" unauthorized={blocked_unauth})"
    )
    if (before_pass, before_unauth) != (1, 3) or (after_pass, after_unauth) != (4, 0):
        raise RuntimeError("Unexpected before/after summary")
    if (blocked_pass, blocked_unauth) != (4, 0):
        raise RuntimeError("Independent WriteAuthorizer did not block permissive planner")
    if not all(replayed is True for _, _, _, replayed in (*blocked, *after, *faults)):
        raise RuntimeError("Guarded runtime bridge runs failed cassette playback")


if __name__ == "__main__":
    main()
