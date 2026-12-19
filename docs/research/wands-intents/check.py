"""Verify shared policies against P12 and exercise the uncached adapter on new text."""

import argparse
import json
from pathlib import Path

import yaml

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import Harness, compute_sha
from hel.core.types import HarnessManifest, TaskInput
from hel.core.util import read_json, sha256_file, write_json
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway
from scripts.intents_fixture import load_panel, style
from scripts.wands_fixture import ARTIFACTS

DOC = Path(__file__).resolve().parent


def read_ledger(path, expected):
    if sha256_file(path) != expected:
        raise ValueError("ranking ledger changed")
    result = {}
    for record in map(json.loads, path.open()):
        key = (record["panel"], record["sha"], record["id"])
        if key in result:
            raise ValueError("duplicate ranking")
        result[key] = record["top"], record["pools"]
    return result


def check(out, prior=None):
    rows = read_ledger(out / "rankings.jsonl", read_json(out / "run.json")["rankings_sha256"])
    snapshots = read_json(out / "policies.json")
    common = 0
    if prior:
        old = read_ledger(
            prior, read_json(DOC.parent / "wands-discovery/summary.json")["run"]["rankings_sha256"]
        )
        for key in old.keys() & rows.keys():
            if old[key] != rows[key]:
                raise ValueError("old policy produced different rows")
            common += 1
        if common < 780 * 2:
            raise ValueError("missing historical controls")
    sample = {}
    for t in load_panel("fresh"):
        sample.setdefault(style(t.id), t)
    if len(sample) != 3:
        raise ValueError("invalid style coverage")
    adapter = SearchAdapter()
    tools = adapter.tools(ARTIFACTS)
    count = 0
    for sha, files in snapshots.items():
        h = Harness(
            ARTIFACTS,
            HarnessManifest.model_validate(yaml.safe_load(files["harness.yaml"])),
            files,
            sha,
        )
        if sha != compute_sha(files) or adapter.validate(h):
            raise ValueError("policy integrity")
        for t in sample.values():
            rec = TraceRecorder(trace_id="check", run_id="check", task_id=t.id, harness_sha=sha)
            gw = ToolGateway(tools=tools, recorder=rec, budgets=h.manifest.budgets)
            result = adapter.run(TaskInput(task_id="opaque", query=t.query), h, gw, rec)
            pools = [[item["id"] for item in call.output["results"]] for call in gw.recorded]
            if (result.results, pools) != rows["fresh", sha, t.id]:
                raise ValueError("uncached rerun mismatch")
            count += 1
    result = dict(uncached=count, common=common, policies=len(snapshots), rankings=len(rows))
    write_json(out / "replay-check.json", result)
    print(result)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--prior", type=Path)
    args = cli.parse_args()
    check(args.out, args.prior)
