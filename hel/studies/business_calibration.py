"""Reproduce the two-annotator public payment study without running a provider."""

from pathlib import Path
from typing import Any

from hel.core.util import read_json, sha256_file
from hel.evaluation import business

LABELS = ("supported", "contradicted", "review")
# One-based decisions. DEV 20 asserts a refund where none occurred. SELECTION 5
# says no refund was requested, which does not follow from zero settled refunds.
RESOLVED = {("dev", 20): "contradicted", ("selection", 5): "review"}


def calibrate(root: Path) -> dict[str, Any]:
    protocol = read_json(root / "protocol.json")
    if (
        protocol["source"] != sha256_file(Path(business.__file__))
        or protocol["profile"] != business.PROFILE
        or protocol["thresholds"] != business.THRESHOLDS
    ):
        raise ValueError("Scorer or thresholds differ from the frozen protocol")
    report: dict[str, Any] = {
        "profile": business.PROFILE,
        "source": protocol["source"],
        "thresholds": business.THRESHOLDS,
    }
    seen: set[str] = set()
    for split in ("dev", "selection"):
        paths = [root / f"{split}{suffix}.json" for suffix in ("", "-a", "-b")]
        if any(sha256_file(path) != protocol["files"][path.name] for path in paths):
            raise ValueError("Study input changed")
        rows, a, b = map(read_json, paths)
        matrix = {x: dict.fromkeys(LABELS, 0) for x in LABELS}
        families = set()
        conflicts = []
        for i, (row, first, second) in enumerate(zip(rows, a, b, strict=True), 1):
            family, total, captured, refund, unit, text = row
            if family in seen:
                raise ValueError("Overlapping family")
            families.add(family)
            if first != second:
                conflicts.append(i)
                first = RESOLVED[split, i]
            matrix[first][business.assess(business.facts(total, captured, refund, unit), text)] += 1
        seen.update(families)
        abstained = sum(x["review"] for x in matrix.values())
        false_support = sum(matrix[k]["supported"] for k in ("review", "contradicted"))
        coverage = 1 - abstained / len(rows)
        report[split] = dict(
            n=len(rows),
            families=len(families),
            conflicts=conflicts,
            matrix=matrix,
            abstained=abstained,
            coverage=coverage,
            false_support=false_support,
            meets_thresholds=coverage >= business.THRESHOLDS["minimum_coverage"]
            and false_support <= business.THRESHOLDS["max_false_support"],
        )
    return report
