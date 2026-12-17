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

An agent that ends with a message to the customer (``metadata["reply"]``) has it
checked by ``reply_contains``; the message never changes the world.
"""

from __future__ import annotations

from hel.core.types import RunRecord, Score, Task
from hel.twin.checks import REPLY_ID, REPLY_TABLE, label, run_checks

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
    final = run.world.final_state
    reply = run.output.metadata.get("reply") if run.output else None
    if isinstance(reply, str):
        # The agent's final message is visible to ``reply_contains`` and to nothing that
        # reads real tables: the world has no table of this name.
        final = {**final, REPLY_TABLE: {REPLY_ID: {"text": reply}}}
    results = run_checks(
        [(c.check, c.args) for c in task.checks],
        task.world.state,
        final,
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


def score_run(task: Task, run: RunRecord) -> Score:
    if task.checks:
        return score_world(task, run)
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
