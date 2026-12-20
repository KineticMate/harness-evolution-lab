"""Only render the allowlisted aggregate cells of the optional payment report."""

from typing import get_args

from hel.core.util import read_json
from hel.dashboard.html import Child, Safe, table, tag
from hel.dashboard.store import Store
from hel.evaluation.business import PROFILE, THRESHOLDS, Status

LABELS: tuple[str, ...] = get_args(Status)


def payment_panel(store: Store) -> Safe:
    path = store.root / "business-calibration.json"
    if not store.readable_file(path):
        return Safe("")
    rows: list[list[Child]] = []
    try:
        report = read_json(path)
        if report["profile"] != PROFILE or report["thresholds"] != THRESHOLDS:
            raise ValueError
        for split in ("dev", "selection"):
            stats = report[split]
            matrix = stats["matrix"]
            counts = [matrix[x][y] for x in LABELS for y in LABELS]
            if any(type(n) is not int or n < 0 for n in counts):
                raise ValueError
            total = sum(counts)
            if total != stats["n"] or total < 1:
                raise ValueError
            abstain = sum(counts[2::3])
            false_support = counts[3] + counts[6]
            passed = (total - abstain) / total >= THRESHOLDS[
                "minimum_coverage"
            ] and false_support <= THRESHOLDS["max_false_support"]
            rows.append(
                [
                    split.upper(),
                    total,
                    f"{(total - abstain) / total:.1%}",
                    abstain,
                    false_support,
                    counts[0],
                    counts[4],
                    "Met" if passed else "Failed",
                ]
            )
    except (OSError, ValueError, TypeError, KeyError):
        return tag("p", "Invalid payment calibration report", cls="muted")
    return tag(
        "section",
        tag("h2", "Payment reply calibration"),
        tag(
            "p",
            "Research only. Coverage excludes abstentions. "
            f"Require at least {THRESHOLDS['minimum_coverage']:.0%} coverage "
            f"and at most {THRESHOLDS['max_false_support']} false supports. "
            "A supported reply alone does not verify an action.",
        ),
        table(
            [
                "Split",
                "Cases",
                "Coverage",
                "Review",
                "False support",
                "Correct support",
                "Correct contradiction",
                "Thresholds",
            ],
            rows,
        ),
    )
