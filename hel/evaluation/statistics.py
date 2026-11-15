"""Uncertainty for paired comparisons.

The unit of resampling is the task *family*: tasks inside a family are paraphrases
and therefore not independent, so a task-level bootstrap would overstate certainty.
"""

from __future__ import annotations

import random
from collections import defaultdict

BOOTSTRAP_SAMPLES = 4000
BOOTSTRAP_SEED = 1729
CI_METHOD = (
    f"paired cluster bootstrap over task families, {BOOTSTRAP_SAMPLES} resamples, "
    f"percentile 95% interval, seed {BOOTSTRAP_SEED}"
)


def cluster_bootstrap_ci(
    deltas: list[tuple[str, float]], *, samples: int = BOOTSTRAP_SAMPLES, seed: int = BOOTSTRAP_SEED
) -> tuple[float, float]:
    """``deltas`` is a list of (family_id, candidate - baseline). Returns a 95% CI of the mean."""
    by_family: dict[str, list[float]] = defaultdict(list)
    for family, delta in deltas:
        by_family[family].append(delta)
    families = sorted(by_family)
    if not families:
        return (0.0, 0.0)
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(samples):
        total, count = 0.0, 0
        for _ in families:
            values = by_family[families[rng.randrange(len(families))]]
            total += sum(values)
            count += len(values)
        means.append(total / count)
    means.sort()
    return (means[int(0.025 * samples)], means[min(samples - 1, int(0.975 * samples))])


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = q * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)
