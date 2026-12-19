"""Post-lock replay of control outputs and a stricter, descriptive sensitivity analysis."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from hel.core.util import read_json, read_jsonl
from scripts.audit_p14b import require
from scripts.p14c_eval import Cache, execute
from scripts.run_families import STUDY, fresh, protocol


def analyze():
    dev, panel, _, controls, pins = protocol()
    tasks, _ = fresh(dev, panel, pins)
    archived = {r["sha"]: r for r in read_jsonl(STUDY / "fresh-grades.jsonl")}
    measured = {}
    details = {}
    calls = 0
    for name, harness in controls.items():
        cache = Cache()
        replay, _, n = execute(harness, tasks, dev.fixture_dir, cache, [t.id for t in tasks])
        calls += n
        saved = archived[harness.sha]
        require(
            n == len(tasks) and all(replay[k] == saved[k] for k in ("scores", "rankings")),
            "replay differs from archived scores",
        )
        counts = dict(
            exclusion=0,
            broad=0,
            multi=0,
            full_multi=0,
            all_broad_ids=0,
            covered_groups=0,
            forbidden_queries=0,
        )
        for t in tasks:
            ids = set(saved["rankings"][t.id])
            hits = sum(bool(ids.intersection(g)) for g in t.relevant_groups)
            forbidden = ids.intersection(t.forbidden)
            counts["covered_groups"] += hits
            counts["forbidden_queries"] += bool(forbidden)
            if t.category == "multi_item":
                counts["multi"] += saved["scores"][t.id]
                counts["full_multi"] += hits == 3 and not forbidden
            elif t.category == "specific_exclusion":
                counts["exclusion"] += saved["scores"][t.id]
            else:
                counts["broad"] += saved["scores"][t.id]
                counts["all_broad_ids"] += set(t.relevant_groups[0]) <= ids
            if name in {"ties", "context", "combined"}:
                details.setdefault(t.id, {})[name] = dict(
                    pass_grade=saved["scores"][t.id],
                    groups=hits,
                    forbidden=sorted(forbidden),
                    top=saved["rankings"][t.id],
                    added=cache.scored[t.id].run.output.metadata["expanded_terms"],
                )
        measured[name] = counts
    # Keep only failures of the gate choice or changes in relevance after it.
    relevant = {
        i: d
        for i, d in details.items()
        if not d["ties"]["pass_grade"] or len({v["groups"] for v in d.values()}) > 1
    }
    return dict(calls=calls, controls=measured, observations=relevant)


if __name__ == "__main__":
    result = analyze()
    require(result == read_json(STUDY / "diagnosis.json"), "diagnostic archive drift")
    print(f"Verified {result['calls']} additional control replays and all recorded deltas.")
