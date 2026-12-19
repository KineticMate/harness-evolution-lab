"""Post hoc diagnostic only. Supply the original query boundaries to frozen G0."""

import argparse
import json
from collections import Counter
from itertools import zip_longest
from pathlib import Path

from scripts.wands_fixture import load_panel, style


def analyze(out):
    locked = json.loads((out / "locked.json").read_text())
    base = next(r["sha"] for r in locked if r["g"] == 0)
    references = {r["sha"] for r in locked if r["arm"] == "current" and r["g"] == 1}
    rows = {
        (r["sha"], r["id"]): r
        for r in map(json.loads, (out / "rankings.jsonl").open())
        if r["panel"] == "final" and r["sha"] in references | {base}
    }
    tasks = load_panel("final")
    result = {}
    for i in range(0, len(tasks), 4):
        t, *singles = tasks[i : i + 4]
        if len(singles) != 3 or t.relevant_groups != [s.relevant_groups[0] for s in singles]:
            raise ValueError("unexpected triple layout")
        top = [rows[base, s.id]["top"] for s in singles]
        interleaved = [item for rank in zip_longest(*top) for item in rank if item is not None]
        known = list(dict.fromkeys(interleaved))[:5]
        for label in ("all", style(t.id)):
            c = result.setdefault(label, Counter())
            c["lists"] += 1

            def complete(items, groups=t.relevant_groups):
                return all(not set(items).isdisjoint(group) for group in groups)

            c["complete_known"] += complete(known)
            c["complete_base"] += complete(rows[base, t.id]["top"])
            c["complete_any_five_from_fifteen"] += complete(interleaved)
            for sha in references:
                r = rows[sha, t.id]
                c["multi_" + sha[:8]] += len(r["pools"]) > 1
                c["complete_" + sha[:8]] += complete(r["top"])
                c["known_only_" + sha[:8]] += complete(known) and not complete(r["top"])
                c["auto_only_" + sha[:8]] += complete(r["top"]) and not complete(known)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    out = cli.parse_args().out
    if not (out / "run.json").is_file():
        raise ValueError("incomplete study")
    print(json.dumps(analyze(out), indent=2, sort_keys=True))
