"""Stop spending search effort when a window of completed rounds gains too little."""

import math
from dataclasses import dataclass, field


@dataclass
class ProgressWindow:
    """Track net percentage-point changes in the leader's paired DEV success."""

    patience: int
    minimum_pp: float
    gains: list[float] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        if self.patience < 1 or not 0 < self.minimum_pp <= 100:
            raise ValueError("Positive patience and minimum progress in (0, 100] pp required")

    def observe(self, gain_pp: float) -> bool:
        if not math.isfinite(gain_pp) or abs(gain_pp) > 100:
            raise ValueError("Invalid DEV gain")
        self.gains.append(gain_pp)
        recent = self.gains[-self.patience :]
        return len(recent) == self.patience and math.fsum(recent) + 1e-10 < self.minimum_pp
