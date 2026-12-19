"""Regrade the archived top-five outputs and replay every promotion decision."""

import csv
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from hel.core.util import read_json, read_jsonl
from scripts.audit_p14b import require
from scripts.run_families import STUDY, fresh, protocol, summarize
from scripts.run_p14b import digest

PIN = "89ab3d119be3b71af75925e40f1677e41533da6be4246ce0c4c6006d01400cae"


def main():
    dev, panel, products, _, pins = protocol()
    require(digest(pins) == PIN and pins == read_json(STUDY / "protocol.json"), "protocol drift")
    lock = read_json(STUDY / "locked.json")
    trials = read_json(STUDY / "trials.json")
    approval = read_json(STUDY / "gate.json")
    known = read_jsonl(STUDY / "gate-grades.jsonl")
    tasks, _ = fresh(dev, panel, pins)
    unique = read_jsonl(STUDY / "fresh-grades.jsonl")
    by_sha = {b["sha"]: b for b in unique}
    expected = [r["sha"] for r in lock] + pins["direct"]
    require(len(by_sha) == len(unique) and set(expected) == set(by_sha), "unexpected grades")
    summary, rows = summarize(
        STUDY,
        dev,
        panel,
        products,
        lock,
        trials,
        pins,
        known,
        approval,
        tasks,
        [by_sha[key] for key in expected],
        read_json(STUDY / "pools.json"),
    )
    require(summary == read_json(STUDY / "summary.json"), "summary mismatch")
    with (STUDY / "results.csv").open() as stream:
        require(
            list(csv.DictReader(stream)) == [{k: str(v) for k, v in row.items()} for row in rows],
            "per-seed results drift",
        )
    print(
        f"Verified {len(rows)} checkpoints, {len(pins['direct'])} controls, "
        f"{len(approval['held'])} fold decisions and {len(tasks)} fresh requests."
    )


if __name__ == "__main__":
    main()
