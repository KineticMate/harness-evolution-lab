"""Replay changed Exact hits for the common G0–G2 path after the main study."""

import argparse

from analyze import ledgers
from execute import frozen
from prepare import ART, DOC, P9, annotations, check, read, save

from hel.adapters.search.agent import SearchAdapter
from hel.core.types import Budgets, TaskInput
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway


def replay():
    raw, _ = ledgers(ART, 42994)
    configs = {h.sha: h for h in frozen()}
    queries, _, exact = annotations()
    lock = read(P9 / "locked.json")

    def leader(arm, g):
        one = {r["sha"] for r in lock if r["arm"] == arm and r["g"] == g}
        check(len(one) == 1, "no common leader")
        return one.pop()

    path = [leader("fixed", 0), leader("fixed", 2), leader("current", 1), leader("current", 2)]
    adapter = SearchAdapter()
    tools = adapter.tools(ART)
    cases = []
    for parent, child in zip(path[:-1], path[1:], strict=True):
        for i in queries:
            key = "q" + i
            if exact[i].isdisjoint(raw[parent][key]["top"]) or not exact[i].isdisjoint(
                raw[child][key]["top"]
            ):
                continue
            pair = []
            for h in [parent, child]:
                rec = TraceRecorder(trace_id=key, run_id=key, task_id=key, harness_sha=h)
                gw = ToolGateway(tools=tools, recorder=rec, budgets=Budgets())
                result = adapter.run(
                    TaskInput(task_id=key, query=queries[i]["query"]), configs[h], gw, rec
                )
                pools = [[p["id"] for p in entry.output["results"]] for entry in gw.recorded]
                check(dict(top=result.results, pool=pools) == raw[h][key], "replay mismatch")
                pair.append(
                    dict(
                        sha=h,
                        top=result.results,
                        excluded=result.metadata["excluded"],
                        added=result.metadata["expanded_terms"],
                        refinement=[
                            s.output for s in rec.ordered() if s.operation == "constraint.refine"
                        ],
                    )
                )
            cases.append(
                dict(
                    task=key,
                    unchanged_pool=raw[parent][key]["pool"] == raw[child][key]["pool"],
                    pair=pair,
                )
            )
    return dict(calls=2 * len(cases), cases=cases)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--write", action="store_true")
    args = cli.parse_args()
    evidence = replay()
    path = DOC / "losses.json"
    if args.write:
        save(path, evidence)
    check(read(path) == evidence, "trace drift")
    print("Verified", evidence["calls"], "native post-study traces")
