"""Replay changed outcomes after lock, without editing a policy or proposing new ones."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))


def replay():
    from hel.evolution.repair_verifier import coverage_delta
    from scripts.p14c_eval import Cache, execute
    from scripts.run_transfer import STUDY, challenge, protocol, read_json, require

    dev, variants, pins = protocol(STUDY / "proof")
    tasks, _ = challenge(dev, pins, queries=STUDY / "queries.json")
    archive = read_json(STUDY / "unique-grades.json")
    report = []
    for src, dst in [("base", "guarded"), ("guarded", "joint")]:
        old, new = (archive[variants[name].sha] for name in (src, dst))
        for t in tasks:
            diff = coverage_delta(t, old["rankings"][t.id], new["rankings"][t.id])
            change = new["scores"][t.id] - old["scores"][t.id]
            # Focus on lost relevance plus any retrieval-driven pass changes.
            if not (diff["lost_groups"] or (change and dst == "joint")):
                continue
            traces = {}
            for name in (src, dst):
                h = variants[name]
                cache = Cache()
                block, _, n = execute(h, [t], dev.fixture_dir, cache, [t.id])
                ids = block["rankings"][t.id]
                require(n == 1 and ids == archive[h.sha]["rankings"][t.id], "replay mismatch")
                traces[name] = dict(
                    top=ids,
                    spans=[
                        dict(operation=s.operation, inputs=s.input, outputs=s.output)
                        for s in cache.spans[t.id]
                        if s.operation in {"query.rewrite", "constraint.refine"}
                    ],
                )
            report.append(dict(task_id=t.id, delta=change, coverage=diff, traces=traces))
    return dict(calls=2 * len(report), observations=report)


if __name__ == "__main__":
    from scripts.run_transfer import STUDY, read_json, require

    result = replay()
    require(result == read_json(STUDY / "trace-changes.json"), "trace archive drift")
    print(f"Verified {result['calls']} post-lock diagnostic replays.")
