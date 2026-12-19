"""Regrade archived results and optionally replay all seven controls on known DEV."""

import argparse
import csv
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

PIN = "a07b3c0f053ab66ba9063fcb238a43ef7614036616053a820f293ed665967b5e"


def development(dev, variants):
    from hel.evolution.capability_gap import _observed_pool
    from scripts.p14c_eval import Cache, execute
    from scripts.transfer_metrics import group_profile, pool_profile

    reports = {}
    pools = {}
    for name, h in variants.items():
        mem = Cache()
        result, _, n = execute(h, dev.tasks, dev.fixture_dir, mem, [t.id for t in dev.tasks])
        if n != len(dev.tasks):
            raise ValueError("Invalid DEV replay count")
        reports[name] = result
        pools[name] = {t.id: sorted(_observed_pool(mem.spans[t.id])) for t in dev.tasks}
    return dict(
        passes={k: sum(b["scores"].values()) for k, b in reports.items()},
        calls=len(variants) * len(dev.tasks),
        against_base={k: group_profile(dev.tasks, reports["base"], b) for k, b in reports.items()},
        retrieval=pool_profile(dev.tasks, pools["guarded"], pools["joint"]),
    )


def main():
    from hel.core.util import read_json
    from scripts.run_transfer import STUDY, challenge, digest, protocol, require, summarize

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay-dev", action="store_true")
    args = parser.parse_args()
    dev, variants, pins = protocol(STUDY / "proof")
    require(digest(pins) == PIN and read_json(STUDY / "protocol.json") == pins, "protocol drift")
    lock = read_json(STUDY / "locked.json")
    trials = read_json(STUDY / "trials.json")
    require(
        digest(lock) == "92d03694ab6c5ef2b886d623331f266243ba871d611f03fc4c30bee60a5fa84c",
        "checkpoint drift",
    )
    tasks, products = challenge(dev, pins, queries=STUDY / "queries.json")
    archive = read_json(STUDY / "unique-grades.json")
    require(set(archive) == {r["sha"] for r in lock}.union(pins["direct"]), "archive drift")
    blocks = [archive[r["sha"]] for r in lock]
    direct = [archive[k] for k in pins["direct"]]
    result = summarize(
        STUDY, pins, lock, trials, blocks, direct, tasks, products, read_json(STUDY / "pools.json")
    )
    require(result == read_json(STUDY / "summary.json"), "summary mismatch")
    with (STUDY / "results.csv").open(newline="") as stream:
        for record, row, block in zip(csv.DictReader(stream), lock, blocks, strict=True):
            fields = {
                **row,
                "test_passes": sum(block["scores"].values()),
                "test_size": len(tasks),
                "forbidden_hits": block["forbidden_hits"],
            }
            require(record == {k: str(v) for k, v in fields.items()}, "CSV mismatch")
    print(f"Verified {len(blocks)} checkpoints and {len(direct)} controls on {len(tasks)} tasks.")
    if args.replay_dev:
        require(
            development(dev, variants) == read_json(STUDY / "dev-replay.json"), "DEV replay drift"
        )
        print("Verified DEV replay on all 237 development tasks.")


if __name__ == "__main__":
    main()
