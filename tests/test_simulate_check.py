"""scripts/simulate_check.py, which gives the numbers in ADR-0021."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "simulate_check.py"


def test_a_few_trials_of_the_simulation() -> None:
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--trials", "2"], capture_output=True, text=True, timeout=60
    )

    assert done.returncode == 0, done.stderr
    assert "True gain 0 points, 40 tasks: BETTER 0.0%, WORSE 0.0%\n" in done.stdout
    assert "True gain 20 points, 40 tasks: BETTER 100.0%, WORSE 0.0%\n" in done.stdout
    assert "at least one BETTER in 10 checks: 50.0%\n" in done.stdout
    # The critical rule rules out BETTER, whatever the gain.
    assert done.stdout.endswith("100.0% with a softer one, 0.0% with the accepted one\n")
