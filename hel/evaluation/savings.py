"""Family bootstrap for relative economic metrics."""

import random
from collections import defaultdict
from collections.abc import Callable

from hel.evaluation.statistics import BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED


def paired_cluster_bootstrap_saving_ci(
    pairs: list[tuple[str, float, float]],
    *,
    statistic: Callable[[list[float]], float] | None = None,
    samples: int = BOOTSTRAP_SAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float] | None:
    """CI for percentage saving, with a denominator from each bootstrap replica.

    A zero aggregate denominator in a resampled panel invalidates the interval.
    An individual free execution need not invalidate its whole family.
    """
    if not pairs or not any(b > 0 for _, b, _ in pairs):
        return None
    if all(b == c and b > 0 for _, b, c in pairs):
        return (0.0, 0.0)
    by_family: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for family, baseline, candidate in pairs:
        by_family[family].append((baseline, candidate))
    families = sorted(by_family)
    summary = statistic or (lambda values: sum(values) / len(values))
    rng = random.Random(seed)
    savings: list[float] = []
    for _ in range(samples):
        baseline_values: list[float] = []
        candidate_values: list[float] = []
        for _ in families:
            for baseline, candidate in by_family[families[rng.randrange(len(families))]]:
                baseline_values.append(baseline)
                candidate_values.append(candidate)
        baseline_value = summary(baseline_values)
        if baseline_value <= 0:
            return None
        savings.append(100 * (baseline_value - summary(candidate_values)) / baseline_value)
    savings.sort()
    return (
        savings[int(0.025 * samples)],
        savings[min(samples - 1, int(0.975 * samples))],
    )
