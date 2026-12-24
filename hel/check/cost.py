"""What a check costs. All money is counted here."""

from __future__ import annotations

from typing import Any

# Money is a whole number of this small unit. In Python 0.1 + 0.1 + 0.1 is more than 0.3, and that
# would stop a check that has reached its limit exactly.
USD = 10**12
CENT = USD // 100
HIGHEST_PRICE = 10**9  # a larger number is a mistake


def units(value: object) -> int | None:
    """An amount in USD from a settings file or from an agent. None if it is no price."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return round(value * USD) if 0 <= value < HIGHEST_PRICE else None


def usd(amount: int, *, exact: bool = False) -> str:
    """Rounded up, so that nothing looks cheaper than it was. Small amounts get more digits."""
    step = 1 if exact else CENT
    while step > 1 and amount < 100 * step:
        step //= 10
    whole, rest = divmod(-(-amount // step) * step, USD)
    return f"USD {whole}.{f'{rest:012}'.rstrip('0').ljust(2, '0')}"


def estimate(costs: list[int], runs: int) -> int:
    """What this many runs cost if their average is that of ``costs``."""
    return -(-sum(costs) * runs // len(costs))


def lowest_limit(costs: list[int], runs: int) -> int:
    """The limit that lets this many runs finish if they cost as much as ``costs``, in any order.

    HEL counts a run in progress as the most expensive one, and the last run can be the cheapest.
    """
    return estimate(costs, runs) + max(costs) - min(costs)


def limit_needed(costs: list[int], runs: int, parallel: int) -> int:
    """The limit that HEL names. It has room for ``parallel`` runs as expensive as the highest."""
    room_for_all = estimate(costs, runs - parallel) + parallel * max(costs)
    return max(room_for_all, lowest_limit(costs, runs))


def full_cents(amount: int) -> int:
    return -(-amount // CENT) * CENT


class Costs:
    """What the runs of one check have cost, and whether one more fits the limit.

    A run without a report counts at the highest reported cost. That can be a run in progress, one
    that ended without a report, or one that HEL ended itself. Until a run has reported something,
    the highest cost that was known before the check counts.
    """

    def __init__(self, known: list[int], limit: int | None = None) -> None:
        self.known = known
        self.limit = limit
        self.allowed = 0  # every run that ``allow`` said yes to
        self.started = 0  # those whose agent command has started, also when it has ended
        self.reported: list[int] = []
        self.refused: list[Any] = []  # what agents reported and what is no price

    def allow(self) -> bool:
        """Ask before each run. All runs of the check, with this one, must fit the limit."""
        if self.limit is not None and self._cost(self.allowed + 1) > self.limit:
            return False
        self.allowed += 1
        return True

    def _cost(self, runs: int) -> int:
        return sum(self.reported) + (runs - len(self.reported)) * (self.highest or 0)

    def report(self, value: Any) -> None:
        cost = units(value)
        if cost is not None:
            self.reported.append(cost)
        elif value is not None:
            self.refused.append(value)

    @property
    def highest(self) -> int | None:
        return max(self.reported or self.known, default=None)

    def so_far(self) -> list[int]:
        """The cost of every started run, those without a report at the end."""
        return self.reported + [self.highest or 0] * (self.started - len(self.reported))

    def numbers(self) -> dict[str, float | None]:
        """For the report. None when nobody knows the cost."""
        costs = self.so_far()
        known = not costs or self.highest is not None
        return {
            "cost_usd": sum(costs) / USD if known else None,
            "runs_with_estimated_cost": len(costs) - len(self.reported) if known else 0,
            "highest_cost_usd": None if self.highest is None else self.highest / USD,
        }
