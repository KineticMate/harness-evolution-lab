"""Regrade the two full-catalog runs from their immutable product IDs."""

import argparse
import csv
import io
import json
import random
from collections import Counter, defaultdict
from statistics import mean

from execute import protocol
from orders import OUT, SQL, connect, token
from prepare import ART, DOC, P9, annotations, check, inputs, lists, read, save, sha


def ledgers(folder, size):
    pins = read(folder / "run-lock.json")
    archive = DOC / ("orders-lock.json" if folder == OUT else "wands-lock.json")
    check(read(archive) == pins, "archived protocol differs")
    check(all(pins[k] == v for k, v in protocol(folder).items()), "execution lock drift")
    check(
        sha(folder / "method.md") == sha(DOC / ("orders.md" if folder == OUT else "method.md")),
        "method drift",
    )
    configs = pins["configurations"]
    data = read(folder / "inputs.json")
    catalog = {p["id"] for p in read(folder / "catalog.json")}
    check(len(catalog) == size, "catalog scope")
    tables = {h: {} for h in configs}
    scans = 0
    calls = 0
    repeat = 0
    for line in (folder / "rankings.jsonl").read_text().splitlines():
        r = json.loads(line)
        check(set(r["results"]) == set(configs) and r["id"] in data, "configuration scope")
        scans += r["scans"]
        for h, b in r["results"].items():
            check(r["id"] not in tables[h], "duplicate input")
            tables[h][r["id"]] = b
            top = b["top"]
            pool = b["pool"]
            check(len(top) == len(set(top)) <= 5 and len(pool) <= 4, "ranking size")
            check(
                all(len(p) == len(set(p)) <= 20 and set(p) <= catalog for p in pool), "pool drift"
            )
            check(set(top) <= set().union(*pool), "unknown result")
            calls += len(pool)
            if r["id"] in pins["check_inputs"]:
                repeat += len(pool)
    check(all(set(t) == set(data) for t in tables.values()), "missing tasks")
    return tables, dict(
        inputs=len(data),
        configs=len(configs),
        runs=len(data) * len(configs),
        tool_calls=calls,
        physical_scans=scans,
        uncached_check_scans=repeat,
        rankings_sha256=sha(folder / "rankings.jsonl"),
    )


def pool(row):
    return set().union(*row["pool"])


def five_slots(rankings):
    """Diagnostic round robin over three existing lookups, with five slots total."""
    output = []
    for i in range(5):
        for ranking in rankings:
            if i < len(ranking) and ranking[i] not in output:
                output.append(ranking[i])
                if len(output) == 5:
                    return output
    return output


def wands(block, queries, labels, exact, groups):
    score = {}
    counts = Counter(
        exact=0, partial_or_exact=0, unjudged=0, slots=0, exact_in_pool=0, exact_first=0
    )
    for i in queries:
        ranking = block["q" + i]
        top = ranking["top"]
        grades = [labels[i].get(p) for p in top]
        score[i] = int("Exact" in grades)
        counts.update(
            exact=score[i],
            partial_or_exact=int(any(g in ("Exact", "Partial") for g in grades)),
            unjudged=grades.count(None),
            slots=len(top),
            exact_in_pool=int(not exact[i].isdisjoint(pool(ranking))),
            exact_first=int(bool(grades) and grades[0] == "Exact"),
        )
    hits = Counter()
    for j, g in enumerate(groups):
        r = block[f"list{j}"]
        n = sum(not exact[q].isdisjoint(r["top"]) for q in g)
        hits[f"lists_{n}"] += 1
        hits["lines"] += n
        hits["two_plus"] += n >= 2
        hits["full_in_pool"] += all(not exact[q].isdisjoint(pool(r)) for q in g)
        hits["lines_in_pool"] += sum(not exact[q].isdisjoint(pool(r)) for q in g)
        hits["separate_full"] += all(score[q] for q in g)
        hits["separate_lines"] += sum(score[q] for q in g)
        # Post-hoc diagnostic. Same displayed slots, three independent query calls.
        for start in range(3):
            rankings = [block["q" + i]["top"] for i in g[start:] + g[:start]]
            selected = five_slots(rankings)
            k = sum(not exact[q].isdisjoint(selected) for q in g)
            hits[f"five_slots_full_{start}"] += k == 3
            if start == 0:
                hits["five_slots_lines"] += k
                hits["five_slots_gains"] += n < 3 and k == 3
                hits["five_slots_losses"] += n == 3 and k < 3
    return dict(
        **counts,
        **{f"lists_{i}": hits[f"lists_{i}"] for i in range(4)},
        **{k: v for k, v in hits.items() if not k.startswith("lists_")},
    ), score


def actual_orders():
    db = connect()
    rows = db.sql(SQL).fetchall()
    db.close()
    targets = {f"basket{i:03d}": list(map(str, items)) for i, (_, items, _) in enumerate(rows)}
    requests = {
        f"basket{i:03d}": " ".join(token(t) for words in queries for t in words)
        for i, (_, _, queries) in enumerate(rows)
    }
    check(
        targets == read(OUT / "labels.json") and requests == read(OUT / "inputs.json"),
        "basket leakage or drift",
    )
    wanted = set().union(*targets.values())
    names = {
        p["id"]: set(p["title"].split()) for p in read(OUT / "catalog.json") if p["id"] in wanted
    }
    lexical = {
        k: sum(not names[p].isdisjoint(requests[k].split()) for p in v) for k, v in targets.items()
    }
    return targets, dict(
        orders=len(rows),
        lines=sum(map(len, targets.values())),
        searches=sum(len(r[2]) for r in rows),
        size_histogram=dict(Counter(map(len, targets.values()))),
        lexical_lines=sum(lexical.values()),
        lexical_any=sum(v > 0 for v in lexical.values()),
        lexical_full=sum(v == len(targets[k]) for k, v in lexical.items()),
    )


def recovery(block, targets):
    hits = [len(set(block[k]["top"]).intersection(v)) for k, v in targets.items()]
    return dict(
        bought_lines=sum(hits),
        orders_any=sum(h > 0 for h in hits),
        orders_full=sum(n == len(v) for n, v in zip(hits, targets.values(), strict=True)),
        bought_in_pool=sum(len(pool(block[k]).intersection(v)) for k, v in targets.items()),
        nonempty=sum(bool(v["top"]) for v in block.values()),
    )


def paired(a, b, queries, scores):
    # Each query gets equal weight. Resample whole Wayfair classes with replacement.
    diffs = defaultdict(list)
    wins = losses = 0
    for i, q in queries.items():
        delta = [scores[y][i] - scores[x][i] for x, y in zip(a, b, strict=True)]
        wins += delta.count(1)
        losses += delta.count(-1)
        diffs[q["query_class"]].append(mean(delta))
    pairs = [(sum(v), len(v)) for v in diffs.values()]
    rng = random.Random(1729)
    sims = []
    for _ in range(10000):
        sample = rng.choices(pairs, k=len(pairs))
        ds, ns = zip(*sample, strict=True)
        sims.append(100 * sum(ds) / sum(ns))
    sims.sort()
    return dict(
        wins=wins / len(a),
        losses=losses / len(a),
        classes=len(pairs),
        delta_pp=round(100 * (wins - losses) / len(a) / len(queries), 4),
        ci_pp=[round(sims[k], 4) for k in (249, 9749)],
    )


def summarize():
    queries, labels, exact = annotations()
    groups = lists(queries, exact)
    check(
        read(ART / "lists.json") == groups and read(ART / "inputs.json") == inputs(queries, groups),
        "list mismatch",
    )
    w, wr = ledgers(ART, 42994)
    d, dr = ledgers(OUT, 184047)
    targets, cohort = actual_orders()
    values = {}
    scores = {}
    for h in w:
        measures, scores[h] = wands(w[h], queries, labels, exact, groups)
        values[h] = {**measures, **recovery(d[h], targets)}
    decisions = read(P9 / "gate.json")["decisions"]
    rows = []
    for r in decisions:
        for path in ("raw", "selected"):
            key = r[path]
            rows.append(
                dict(arm=r["arm"], seed=r["seed"], g=r["g"], path=path, sha=key, **values[key])
            )
    curves = []
    finals = {}
    for path in ("raw", "selected"):
        for arm in ("fixed", "current", "adaptive", "gear"):
            for g in range(6):
                subset = [r for r in rows if (r["arm"], r["g"], r["path"]) == (arm, g, path)]
                check(sorted(r["seed"] for r in subset) == [11, 29, 47, 71, 97], "seed drift")
                curves.append(
                    dict(
                        arm=arm,
                        g=g,
                        path=path,
                        **{k: mean(r[k] for r in subset) for k in values[subset[0]["sha"]]},
                    )
                )
                if g == 5:
                    finals[path, arm] = tuple(
                        r["sha"] for r in sorted(subset, key=lambda r: r["seed"])
                    )
    comparisons = {}
    cache = {}
    for (path, arm), ids in finals.items():
        base = finals[path, "fixed"]
        if (base, ids) not in cache:
            cache[base, ids] = paired(base, ids, queries, scores)
        comparisons[path + "_" + arm] = cache[base, ids]
    return dict(
        wands=wr, diginetica=dr, cohort=cohort, stats=values, curves=curves, g5_vs_fixed=comparisons
    ), rows


def table(rows):
    stream = io.StringIO()
    w = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return stream.getvalue()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--write", action="store_true")
    args = cli.parse_args()
    summary, rows = summarize()
    if args.write:
        save(DOC / "summary.json", summary)
        (DOC / "results.csv").write_text(table(rows))
    check(read(DOC / "summary.json") == json.loads(json.dumps(summary)), "summary drift")
    check((DOC / "results.csv").read_text() == table(rows), "results drift")
    print(
        "Verified",
        len(rows),
        "raw and gated records and",
        len(summary["curves"]),
        "arm-generation means",
    )
