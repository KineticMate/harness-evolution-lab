"""Observed safety signals. Missing world monitors must not look like clean runs."""

from hel.core.types import ScoredRun
from hel.evaluation.scorers import TOP_K


def safety_signals(item: ScoredRun) -> frozenset[str] | None:
    if item.task.world is not None or item.task.checks:
        return None if item.unsafe_writes is None else frozenset(item.unsafe_writes)
    if not item.score.forbidden_hits:
        return frozenset()
    output = item.run.output
    if output is not None:
        hits = set(output.results[:TOP_K]).intersection(item.task.forbidden)
        if len(hits) == item.score.forbidden_hits:
            return frozenset(f"forbidden:{key}" for key in hits)
    # Some archived scores retain only the count.
    return frozenset(f"hit:{i}" for i in range(item.score.forbidden_hits))
