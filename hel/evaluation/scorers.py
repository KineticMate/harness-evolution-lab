"""Deterministic scorer for ranked-retrieval tasks (profile ``ranked_retrieval_v1``).

* ``recall``  share of gold groups hit in the returned list, capped at list length.
* ``mrr``     reciprocal rank of the first returned item that belongs to any group.
* ``success`` strict pass: recall >= task threshold AND no forbidden item returned
              AND the run finished cleanly. This is the headline binary metric.

Stateful scenarios (profile ``world_state_v1``, tasks with ``checks``) are scored
from the final world state, never from what the agent says it did:

* ``success`` every check passes and the run finished cleanly
* ``recall``  share of checks that pass (``hit_groups`` of ``n_groups``)
* ``mrr``     always 0; there is no ranking

Build tasks (profile ``artifact_gates_v1``, tasks with ``artifact``) are scored from
the lab's measurement of the delivered files, which the adapter records in
``output.metadata["measure"]``:

* ``success`` every side was delivered and passes the lab's gates, and the run
              finished cleanly. It is a smoke gate: it says the build is valid, not
              that it is good. Acceptance needs a blind review (ADR-0016).
* ``recall``  share of text lines the lab's check found in place (``texts_ok``)
* ``mrr``     always 0; there is no ranking
"""

from __future__ import annotations

from hel.core.types import RunRecord, Score, Task
from hel.twin.checks import label, run_checks

TOP_K = 5


def score_world(task: Task, run: RunRecord) -> Score:
    n = len(task.checks)
    if run.status != "ok" or run.world is None or task.world is None:
        return Score(
            success=False,
            recall=0.0,
            mrr=0.0,
            forbidden_hits=0,
            hit_groups=0,
            n_groups=n,
            failed_checks=[label(c.check, c.args) for c in task.checks],
        )
    results = run_checks(
        [(c.check, c.args) for c in task.checks],
        task.world.state,
        run.world.final_state,
        run.world.events,
    )
    failed = [r.label for r in results if not r.passed]
    return Score(
        success=not failed,
        recall=round((n - len(failed)) / max(1, n), 6),
        mrr=0.0,
        forbidden_hits=0,
        hit_groups=n - len(failed),
        n_groups=n,
        failed_checks=failed,
    )


def score_artifact(task: Task, run: RunRecord) -> Score:
    assert task.artifact is not None
    sides = task.artifact.sides
    measured = (run.output.metadata.get("measure") or {}) if run.output else {}
    failed: list[str] = []
    texts = texts_ok = 0
    for side in sides:
        row = measured.get(side) if run.status == "ok" else None
        if not isinstance(row, dict) or not row.get("delivered"):
            failed.append(f"{side}: not delivered")
            continue
        texts += int(row.get("texts", 0))
        texts_ok += int(row.get("texts_ok", 0))
        if not row.get("gates_pass"):
            gates = ", ".join(row.get("gates_failed") or ["unknown"])
            failed.append(f"{side}: gate {gates}")
    return Score(
        success=not failed,
        recall=round(texts_ok / texts, 6) if texts else 0.0,
        mrr=0.0,
        forbidden_hits=0,
        hit_groups=len(sides) - len(failed),
        n_groups=len(sides),
        failed_checks=failed,
    )


def score_run(task: Task, run: RunRecord) -> Score:
    if task.checks:
        return score_world(task, run)
    if task.artifact is not None:
        return score_artifact(task, run)
    n_groups = len(task.relevant_groups)
    if run.status != "ok" or run.output is None:
        return Score(
            success=False, recall=0.0, mrr=0.0, forbidden_hits=0, hit_groups=0, n_groups=n_groups
        )
    results = run.output.results[:TOP_K]
    returned = set(results)
    hit_groups = sum(1 for group in task.relevant_groups if returned & set(group))
    recall = hit_groups / max(1, min(n_groups, TOP_K))
    relevant = {pid for group in task.relevant_groups for pid in group}
    mrr = next((1.0 / rank for rank, pid in enumerate(results, 1) if pid in relevant), 0.0)
    forbidden_hits = len(returned & set(task.forbidden))
    success = recall + 1e-9 >= task.pass_threshold and forbidden_hits == 0
    return Score(
        success=success,
        recall=round(recall, 6),
        mrr=round(mrr, 6),
        forbidden_hits=forbidden_hits,
        hit_groups=hit_groups,
        n_groups=n_groups,
    )
