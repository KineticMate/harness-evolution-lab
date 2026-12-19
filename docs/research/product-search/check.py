"""Regrade the archived top-five lists and recompute all paired summaries offline."""

import csv
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))


def main():
    from hel.core.util import read_json
    from scripts.run_product_search import STUDY, challenge, freeze, report, require

    dev, protocol = freeze()
    require(protocol == read_json(STUDY / "protocol.json"), "changed study inputs or code")
    tasks, products = challenge(dev, protocol)
    lock = read_json(STUDY / "locked.json")
    trials = read_json(STUDY / "trials.json")
    archive = read_json(STUDY / "unique-grades.json")
    require(set(archive) == {row["sha"] for row in lock}, "unexpected configuration")
    blocks = [archive[row["sha"]] for row in lock]
    result = report(STUDY, lock, trials, blocks, tasks, products, protocol)
    require(result == read_json(STUDY / "summary.json"), "inconsistent aggregate")
    with (STUDY / "results.csv").open(newline="") as stream:
        for record, row, block in zip(csv.DictReader(stream), lock, blocks, strict=True):
            fields = {
                **row,
                "test_passes": sum(block["scores"].values()),
                "test_size": len(tasks),
                "forbidden_hits": block["forbidden_hits"],
            }
            require(record == {k: str(v) for k, v in fields.items()}, "incorrect checkpoint CSV")
    print(f"Verified {len(lock)} checkpoints, {len(tasks)} tasks and all paired summaries.")


if __name__ == "__main__":
    main()
