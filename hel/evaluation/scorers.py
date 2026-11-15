"""Deterministic scorer for ranked-retrieval tasks (profile ``ranked_retrieval_v1``).

* ``recall``  share of gold groups hit in the returned list, capped at list length.
* ``mrr``     reciprocal rank of the first returned item that belongs to any group.
* ``success`` strict pass: recall >= task threshold AND no forbidden item returned
              AND the run finished cleanly. This is the headline binary metric.
"""

from __future__ import annotations

from hel.core.types import RunRecord, Score, Task

TOP_K = 5


def score_run(task: Task, run: RunRecord) -> Score:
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
