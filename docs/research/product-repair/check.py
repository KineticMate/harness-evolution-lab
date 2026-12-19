"""Regrade the compact P5 archive without launching GEAR or another search."""

import csv
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

PIN = "b66f4d96cfb3ec6c52b919b0a571012e9f5923d53fa3cc416a9a3582ee698335"


def main():
    from hel.core.util import read_json
    from scripts.audit_search_coverage import coverage
    from scripts.run_repair import STUDY, challenge, digest, protocol, require, summarize

    dev, _, pins = protocol(STUDY / "proof")
    require(digest(pins) == PIN and read_json(STUDY / "protocol.json") == pins, "protocol drift")
    tasks, products = challenge(dev, pins, queries=STUDY / "queries.json")
    lock = read_json(STUDY / "locked.json")
    trials = read_json(STUDY / "trials.json")
    archive = read_json(STUDY / "unique-grades.json")
    require(set(archive) == {r["sha"] for r in lock}.union(pins["direct"]), "archive mismatch")
    blocks = [archive[r["sha"]] for r in lock]
    direct = [archive[key] for key in pins["direct"]]
    require(
        digest(lock) == "c6c76f4f2affe0f7f3b98ad2f6be7538ccc6891f89fe20a7900d55a41bb19149",
        "lock mismatch",
    )
    old, new = read_json(STUDY / "dev-controls.json")
    for record, grade in zip((old, new), direct, strict=True):
        require(
            any(
                row["g"] == 1
                and row["sha"] == record["sha"]
                and archive[row["sha"]]["rankings"] == grade["rankings"]
                for row in lock
            ),
            "unmatched DEV policy",
        )
    diagnostics = dict(
        dev=coverage(dev.tasks, products, old, new), p5=coverage(tasks, products, *direct)
    )
    repaired = {q.id for q in dev.tasks if new["scores"][q.id] > old["scores"][q.id]}
    lost = {q.id for q in dev.tasks if new["scores"][q.id] < old["scores"][q.id]}
    pair = read_json(STUDY / "proof/verification/receipt.json")["paired"]
    require(repaired == set(pair["repaired_task_ids"]) and not lost, "DEV repairs mismatch")
    targets = set(read_json(STUDY / "proof/diagnosis.json")["repair_ids"])
    require(len(targets) == 8 and len(repaired & targets) == 6, "target result mismatch")
    require(diagnostics == read_json(STUDY / "coverage.json"), "coverage drift")
    result = summarize(STUDY, pins, lock, trials, blocks, direct, tasks, products)
    require(result == read_json(STUDY / "summary.json"), "summary mismatch")
    with (STUDY / "results.csv").open(newline="") as stream:
        for record, row, block in zip(csv.DictReader(stream), lock, blocks, strict=True):
            fields = {
                **row,
                "test_passes": sum(block["scores"].values()),
                "test_size": len(tasks),
                "forbidden_hits": block["forbidden_hits"],
            }
            require(record == {k: str(v) for k, v in fields.items()}, "incorrect checkpoint CSV")
    print(f"Verified direct controls, {len(lock)} checkpoints and {len(tasks)} tasks.")


if __name__ == "__main__":
    main()
