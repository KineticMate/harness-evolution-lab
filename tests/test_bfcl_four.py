import pytest

from scripts.bfcl_cases import WHEEL
from scripts.bfcl_four_report import paired
from scripts.bfcl_fresh import audit


def test_repeats_are_not_independent_trials():
    rows = [
        dict(arm=a, case=i, model="m", ok=(a == "P" and i < 4))
        for a in ("B", "P")
        for i in range(100)
        for _ in range(2)
    ]
    assert paired(rows, "m", "B", "P") == (4, 0, 0.125)
    with pytest.raises(ValueError):
        paired(rows[:-2], "m", "B", "P")


@pytest.mark.skipif(not WHEEL.exists(), reason="needs pinned BFCL data")
def test_fresh_reference_cases():
    assert sum(audit().values()) == 200
