"""Plan or run a fixed, single-factor public search-llm comparison."""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path

from hel.adapters.search_llm.agent import MODEL, PRICES, ModelPolicy
from hel.control.policy import load_gate
from hel.control.spend import ledger_scope
from hel.core.adapter import get_adapter
from hel.core.harness import resolve_harness
from hel.core.util import canonical_json, sha256_text, write_json
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import load_dataset
from hel.evaluation.noise import load_archived_samples
from hel.evaluation.runner import evaluate
from hel.evolution.selection import constraint_violations


def factor(base, candidate):
    if base.manifest.adapter != "search-llm" or candidate.manifest.adapter != "search-llm":
        raise ValueError("only search-llm is supported")
    changes = {
        k
        for k in base.files.keys() | candidate.files.keys()
        if base.files.get(k) != candidate.files.get(k)
    }
    if changes and changes <= set(base.manifest.allowed_mutations) and MODEL not in changes:
        return "harness"
    if changes == {MODEL}:
        a, b = (ModelPolicy.model_validate(h.yaml(MODEL)).model_dump() for h in (base, candidate))
        diff = [k for k in a if a[k] != b[k]]
        if diff in (["model"], ["effort"]):
            return diff[0]
    raise ValueError("change exactly one factor: allowed harness files, model or effort")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--out", type=Path, required=True, help="new directory")
    parser.add_argument("--split", choices=("dev", "selection"), default="dev")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--archive", action="store_true", help="read existing repeats 0..2 only")
    mode.add_argument("--approve-plan", help="execute the exact plan SHA with the stated cap")
    parser.add_argument("--budget-usd", type=float)
    args = parser.parse_args(argv)
    base, cand = map(resolve_harness, (args.baseline, args.candidate))
    adapter = get_adapter("search-llm")
    data = load_dataset("search-v2", args.split)
    gate = load_gate().selection
    if args.archive and args.budget_usd is not None:
        parser.error("archive does not accept a budget")
    if not args.archive and (
        args.budget_usd is None or not math.isfinite(args.budget_usd) or args.budget_usd <= 0
    ):
        parser.error("a live plan needs a finite positive --budget-usd")
    n = 3 if args.archive else 5
    plan = dict(
        factor=factor(base, cand),
        baseline=base.sha,
        candidate=cand.sha,
        dataset=data.describe(),
        fixture=adapter.fixture_sha(data.fixture_dir),
        prices=PRICES,
        metric="paired success delta pp",
        gate=gate.model_dump(),
        repeats=n,
        execution="archive" if args.archive else "fresh",
        runs=len(data.tasks) * n * (2 if args.archive else 3),
        budget_usd=args.budget_usd,
        noise="separate matched A/A block for fresh runs",
        stopping="fixed sample, abort on incomplete block or budget refusal",
    )
    for h in (base, cand):
        if errors := adapter.validate(h):
            parser.error(str(errors))
    digest = sha256_text(canonical_json(plan))
    if args.approve_plan is not None and args.approve_plan != digest:
        parser.error("plan changed or approval SHA mismatch")
    args.out.mkdir(parents=True, exist_ok=False)
    write_json(args.out / "plan.json", dict(plan=plan, sha=digest))
    print("Plan", digest, plan["runs"], "task executions")
    if not args.archive and args.approve_plan is None:
        return
    if args.archive:
        a, b = (load_archived_samples(h, data, list(range(n))) for h in (base, cand))
        blocks = {"paired": (a, b)}
    else:
        os.environ["HEL_ARTIFACTS"] = str(args.out.resolve() / "store")
        arms = [[], [], []]
        with ledger_scope(args.budget_usd, args.out):
            for r in range(n):
                for i in (0, 1, 2) if r % 2 == 0 else (2, 1, 0):
                    rows = evaluate((base, cand, base)[i], data, repeat=r + (n if i == 2 else 0))
                    if any(s.run.status != "ok" for s in rows):
                        raise RuntimeError("incomplete sample, withholding comparison")
                    arms[i].append(rows)
        blocks = {"paired": (arms[0], arms[1]), "aa": (arms[0], arms[2])}
    results = {}
    for name, (left, right) in blocks.items():
        if any(s.run.status != "ok" for group in (left, right) for repeat in group for s in repeat):
            raise RuntimeError("incomplete archive")
        report = build_report(left, right, data, deterministic=False)
        results[name] = dict(
            report=report.model_dump(exclude={"per_task"}),
            constraints=constraint_violations(report, gate),
            sample_cost_units=sum(
                s.run.cost_units for group in (left, right) for repeat in group for s in repeat
            ),
        )
        print(name, report.delta_pp, report.ci95_pp)
    write_json(args.out / "results.json", dict(plan_sha=digest, results=results))


if __name__ == "__main__":
    main()
