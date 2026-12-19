"""Re-run the winning edits through unwrapped HEL and check the discovery ballots."""

import argparse
import json
from collections import Counter
from pathlib import Path

import yaml

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import Harness, compute_sha
from hel.core.types import HarnessManifest, TaskInput
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway
from scripts.wands_fixture import ARTIFACTS, load_panel, style


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    out = parser.parse_args().out

    def read(name):
        return json.loads((out / name).read_text())

    locked = read("locked.json")
    probes = read("probes.json")
    policies = read("policies.json")
    rankings = {
        (r["panel"], r["sha"], r["id"]): r for r in map(json.loads, (out / "rankings.jsonl").open())
    }
    if set(policies) != {r[k] for r in locked for k in ("sha", "approved")}:
        raise ValueError("unlocked config")
    groups = Counter()
    sample = []
    for panel in ("final", "original", "all"):
        for t in load_panel(panel):
            group = (
                style(t.id) if panel == "final" and t.category == "list" else (panel, t.category)
            )
            if groups[group] < 2:
                groups[group] += 1
                sample.append((panel, t))
    agent = SearchAdapter()
    tools = agent.tools(ARTIFACTS)

    def execute(h, t):
        trace = TraceRecorder(trace_id=t.id, run_id=t.id, task_id=t.id, harness_sha=h.sha)
        gw = ToolGateway(tools=tools, recorder=trace, budgets=h.manifest.budgets)
        result = agent.run(TaskInput(task_id=t.id, query=t.query), h, gw, trace)
        pools = [[item["id"] for item in call.output["results"]] for call in gw.recorded]
        return result.results, pools

    hits = {}
    checks = 0
    for sha, files in policies.items():
        h = Harness(
            ARTIFACTS,
            HarnessManifest.model_validate(yaml.safe_load(files["harness.yaml"])),
            files,
            sha,
        )
        if compute_sha(files) != sha or agent.validate(h):
            raise ValueError("invalid policy")
        for panel, t in sample:
            row = rankings[panel, sha, t.id]
            if execute(h, t) != (row["top"], row["pools"]):
                raise ValueError("uncached replay mismatch")
            checks += 1
        hits[sha] = []
        for t in load_panel("discovery"):
            top, pools = execute(h, t)
            n = sum(bool(set(top).intersection(g)) for g in t.relevant_groups)
            hits[sha].append((t, n, len(pools)))
    votes = 0
    for parent, receipt in probes.items():
        if parent not in hits:
            continue
        for probe in receipt["probes"].values():
            if probe["sha"] not in hits:
                continue
            wins = losses = guard_losses = net = calls = 0
            for (task, old, _), (_, new, used) in zip(
                hits[parent], hits[probe["sha"]], strict=True
            ):
                target = len(task.relevant_groups)
                wins += old < target and new == target
                losses += old == target and new < target
                guard_losses += target == 1 and new < old
                net += new - old
                calls += used
            if (wins, losses, guard_losses, net, calls) != tuple(
                probe[k] for k in ("wins", "losses", "guard_losses", "net_groups", "calls")
            ):
                raise ValueError("proposal ballot mismatch")
            votes += 1
    if not votes or not checks:
        raise ValueError("no comparisons")
    result = dict(
        sampled_rankings=checks,
        policies=len(policies),
        discovery_tasks=len(hits[locked[0]["sha"]]),
        recounted_probes=votes,
    )
    print(result)
    (out / "replay-check.json").write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
