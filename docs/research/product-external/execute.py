"""Run unmodified HEL on frozen external inputs, without the judgment table."""

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml
from prepare import ART, DOC, P9, ROOT, check, read, save, sha

sys.path.insert(0, str(ROOT))

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import Harness, compute_sha
from hel.core.types import Budgets, HarnessManifest, TaskInput
from hel.core.util import canonical_json
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway

BASE = "c2f5f093095596ac96380b04997b900f247c2a67"


def frozen():
    config = read(ART / "frozen.json")
    decisions = read(P9 / "gate.json")["decisions"]
    rows = read(P9 / "locked.json")
    check(len(decisions) == len(rows) == 120, "unexpected checkpoint count")
    for r, d in zip(rows, decisions, strict=True):
        check(
            all(r[k] == d[k] for k in ("arm", "seed", "g")) and r["sha"] == d["raw"], "invalid lock"
        )
    check(
        set(config) == {r[k] for r in decisions for k in ("raw", "selected", "reference")},
        "missing policies",
    )
    for key, files in config.items():
        check(compute_sha(files) == key, "harness drift")
        manifest = HarnessManifest.model_validate(yaml.safe_load(files["harness.yaml"]))
        h = Harness(root=ART, manifest=manifest, files=files, sha=key)
        check(not SearchAdapter().validate(h), "invalid policy")
        yield h


def protocol(folder):
    subprocess.run(
        [
            "git",
            "diff",
            "--quiet",
            BASE,
            "--",
            "hel",
            "scripts",
            "harnesses",
            "tests/fixtures",
            "docs/research/product-families",
        ],
        cwd=ROOT,
        check=True,
    )
    check(Path(sys.modules["hel"].__file__).resolve().parent == ROOT / "hel", "wrong installation")
    return dict(
        base=BASE,
        files={
            str(p.relative_to(ROOT)): sha(p)
            for p in [
                folder / "catalog.json",
                folder / "inputs.json",
                folder / "method.md",
                DOC / "execute.py",
                ART / "frozen.json",
                P9 / "locked.json",
                P9 / "gate.json",
            ]
        },
        configurations=[h.sha for h in frozen()],
    )


def run_query(task_id, query, policies, tools, *, memo=True):
    # A full native fixture lookup for each unique argument string within this input.
    # No result sharing across different inputs, datasets or distinct arguments.
    cache = {}
    scans = 0

    def lookup(args):
        nonlocal scans
        key = canonical_json(args)
        if not memo or key not in cache:
            cache[key] = tools["catalog_search"].fn(args)
            scans += 1
        return cache[key]

    adapters = {"catalog_search": Tool(name="catalog_search", fn=lookup)}
    results = {}
    for h in policies:
        recorder = TraceRecorder(
            trace_id=task_id, run_id=task_id, task_id=task_id, harness_sha=h.sha
        )
        gateway = ToolGateway(tools=adapters, recorder=recorder, budgets=Budgets())
        answer = SearchAdapter().run(TaskInput(task_id=task_id, query=query), h, gateway, recorder)
        pools = [[item["id"] for item in entry.output["results"]] for entry in gateway.recorded]
        check(
            len(answer.results) <= 5 and len(set(answer.results)) == len(answer.results),
            "invalid top",
        )
        check(set(answer.results) <= set().union(*pools), "fabricated product")
        results[h.sha] = dict(top=answer.results, pool=pools)
    return dict(id=task_id, scans=scans, results=results)


def shard(params):
    folder, part, source, verify = params
    policies = list(frozen())
    tools = SearchAdapter().tools(folder)
    path = folder / f"shard-{part}.jsonl"
    start = time.monotonic()
    with path.open("x") as stream:
        for index, (key, value) in enumerate(source):
            result = run_query(key, value, policies, tools)
            if key in verify:
                independent = run_query(key, value, policies, tools, memo=False)
                check(result["results"] == independent["results"], "memoization changed output")
            print(canonical_json(result), file=stream, flush=True)
            if index % 25 == 0:
                print(part, index + 1, len(source), round(time.monotonic() - start, 1), flush=True)
    return sha(path)


def run(folder, workers):
    pins = protocol(folder)
    tasks = list(read(folder / "inputs.json").items())
    check(tasks and len(tasks) == len(set(k for k, _ in tasks)), "unexpected workload")
    sample = {tasks[0][0], tasks[-1][0]}
    save(folder / "run-lock.json", dict(**pins, check_inputs=sorted(sample)))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        hashes = list(
            pool.map(shard, [(folder, i, tasks[i::workers], sample) for i in range(workers)])
        )
    check(protocol(folder) == pins, "inputs changed")
    by_id = {}
    for part, expected in enumerate(hashes):
        path = folder / f"shard-{part}.jsonl"
        check(sha(path) == expected, "shard drift")
        for line in path.read_text().splitlines():
            b = json.loads(line)
            check(b["id"] not in by_id, "duplicate row")
            by_id[b["id"]] = b
    check(set(by_id) == set(dict(tasks)), "missing inputs")
    with (folder / "rankings.jsonl").open("x") as stream:
        for key, _ in tasks:
            print(canonical_json(by_id[key]), file=stream)
    print(
        "Completed",
        len(tasks),
        len(pins["configurations"]),
        sum(r["scans"] for r in by_id.values()),
        flush=True,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--folder", type=Path, default=ART)
    cli.add_argument("--workers", type=int, default=2)
    args = cli.parse_args()
    run(args.folder.resolve(), args.workers)
