"""Offline screening experiment for a fresh, isolated HEL scripts/demo.sh store."""

import csv
import json
import sys
from pathlib import Path

from gear.core.random import DeterministicRandom
from gear.search.contracts_v1 import SamplingInput, Task
from gear.search.sampling import GEPASampler


def screen(base, deltas, seed, widths):
    """Use only DEV outcomes. Break ties by candidate hash."""
    pool = sorted(deltas)
    if not widths:
        return pool, len(pool) * len(base)
    tasks = tuple(Task(key, family) for key, (family, _) in base.items())
    failures = tuple(key for key, (_, ok) in base.items() if not ok)
    controls = tuple(key for key, (_, ok) in base.items() if ok)
    rng = DeterministicRandom(str(seed))
    required = ()
    cells = 0
    for stage, width in zip(("local", "bridge"), widths, strict=True):
        plan = GEPASampler()(SamplingInput(tasks, failures, stage, required, controls), rng)
        if not plan.task_ids or not set(required).issubset(plan.task_ids):
            raise ValueError("Invalid nested sample")
        cells += len(pool) * (len(plan.task_ids) - len(required))
        scores = {
            sha: sum(weight * deltas[sha][key] for key, weight in plan.weights) for sha in pool
        }
        pool = sorted(pool, key=lambda sha: (-scores[sha], sha))[:width]
        required = plan.task_ids
    return pool, cells + len(pool) * (len(base) - len(required))


def replay(root):
    reports = {}
    for path in sorted(root.glob("experiments/*/report.json")):
        report = json.loads(path.read_text())
        if report["dataset"]["split"] != "dev":
            continue
        key = report["baseline_sha"], report["candidate_sha"]
        if key in reports or report["n_runs_per_task"] != 1:
            raise ValueError("Use a fresh deterministic demo store")
        reports[key] = path.with_name("per_task.csv")
    rounds = []
    for path in sorted(root.glob("rounds/*/decision.json")):
        decision = json.loads(path.read_text())
        base = {}
        deltas = {}
        for verdict in decision["verdicts"]:
            sha = verdict["candidate_sha"]
            with reports[decision["champion_sha"], sha].open() as stream:
                rows = list(csv.DictReader(stream))
            current = {r["task_id"]: (r["family_id"], float(r["baseline_success"])) for r in rows}
            if len(current) != len(rows) or (base and base != current):
                raise ValueError("Mismatched DEV tasks")
            base = current
            deltas[sha] = {
                r["task_id"]: float(r["candidate_success"]) - float(r["baseline_success"])
                for r in rows
            }
        rounds.append((base, deltas, decision))
    if len(rounds) != 5:
        raise ValueError("Expected five demo rounds")
    for widths in [(), "predicted-2", "predicted-3", (2, 1), (3, 2), (4, 3)]:
        cells = hits = eligible = targets = 0
        detail = {}
        for base, deltas, decision in rounds:
            good = {v["candidate_sha"] for v in decision["verdicts"] if v["eligible"]}
            retained = 0
            for seed in range(100):
                if isinstance(widths, str):
                    order = sorted(
                        decision["verdicts"],
                        key=lambda v: (-v["predicted_delta_pp"], v["proposal_id"]),
                    )
                    pool = [v["candidate_sha"] for v in order[: int(widths[-1])]]
                    count = len(base) * len(pool)
                else:
                    pool, count = screen(base, deltas, seed, widths)
                cells += count
                if good:
                    targets += 1
                    retained += decision["winner_sha"] in pool
                    eligible += bool(good.intersection(pool))
            if good:
                detail[decision["champion_sha"][:12]] = retained
                hits += retained
        print(widths or "full", cells / 100, hits, eligible, targets, detail)


if __name__ == "__main__":
    replay(Path(sys.argv[1]))
