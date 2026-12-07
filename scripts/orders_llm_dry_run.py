"""Dry run of the orders-llm agent with the scripted stand-in model. No API key, no spend.

Runs one split of orders-v1 under a harness with ``ScriptedSupportModel`` in place of
Claude, in a throwaway artifact store, and prints success, flow coverage, the cost
profile and an ESTIMATE of what one live evaluation of that split would cost. Token
counts come from the size of the fake transcripts (see ``hel.adapters.orders_llm.fake``),
not from the provider.

    .venv/bin/python scripts/orders_llm_dry_run.py
    .venv/bin/python scripts/orders_llm_dry_run.py --sequential-reads   # one read per turn

The artifact store must not be the real one: recorded fake runs would be reused as
cached samples by a later live evaluation of the same harness.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--harness", default="harnesses/orders-llm-agent")
    parser.add_argument("--split", default="dev", choices=["dev", "selection"])
    parser.add_argument("--artifacts", default=None, help="throwaway artifact dir")
    parser.add_argument("--sequential-reads", action="store_true")
    args = parser.parse_args()

    # The real store is the repo's, whatever the current directory is.
    store = (Path(__file__).resolve().parents[1] / "artifacts").resolve()
    artifacts = Path(args.artifacts or tempfile.mkdtemp(prefix="hel-orders-llm-dry-"))
    if artifacts.resolve() == store:
        print(f"error: use a throwaway artifact dir, not {store}", file=sys.stderr)
        return 2
    os.environ["HEL_ARTIFACTS"] = str(artifacts)

    from hel.adapters.orders_llm.agent import FLOW
    from hel.adapters.orders_llm.fake import ScriptedSupportModel
    from hel.core.adapter import get_adapter
    from hel.core.harness import load_harness
    from hel.evaluation.datasets import load_dataset
    from hel.evaluation.runner import evaluate, load_spans, summarize
    from hel.evolution.round import cost_profile
    from hel.twin.flow import coverage, path_of

    harness = load_harness(Path(args.harness))
    adapter = get_adapter(harness.manifest.adapter)
    if adapter.agent_id != "orders-llm":
        print("error: this dry run is for the orders-llm adapter", file=sys.stderr)
        return 2
    adapter.model_fn = ScriptedSupportModel(parallel_reads=not args.sequential_reads)  # type: ignore[attr-defined]
    dataset = load_dataset("orders-v1", args.split)
    scored = evaluate(harness, dataset)
    summary = summarize(scored)
    profile = cost_profile(scored)
    report = coverage(FLOW, {s.task.id: path_of(s.run, load_spans(s.run.run_id)) for s in scored})

    print(f"Harness: sha256:{harness.short_sha}  split: {args.split}  model: scripted stand-in")
    print(f"Artifacts (throwaway): {artifacts}")
    print(f"Success: {summary['success']:.3f} over {summary['n_tasks']} tasks")
    print(f"Edges visited: {report.edges_visited}/{report.edges_total}")
    for a, b in report.unexpected_edges:
        print(f"  unexpected: {a} -> {b}")
    for key, value in profile.items():
        print(f"{key}: {value}")
    per_task = profile["mean_cost_usd_per_task"]
    one_pass = per_task * len(scored)
    print(
        f"ESTIMATE, not measured: USD {one_pass:.3f} per pass over {args.split}, "
        f"USD {one_pass * adapter.repeats:.3f} per evaluation ({adapter.repeats} repeats)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
