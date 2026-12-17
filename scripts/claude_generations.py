"""Three generations on public search-v2 using the original pilot account."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import time
from types import SimpleNamespace

from claude_pilot import BASE, OUT, RATES, ROOT, Account, model_fn

from hel.adapters.search_llm.agent import SURFACE_GUIDE
from hel.control.policy import load_gate
from hel.control.spend import SpendLimitReached, estimate_model_call, ledger_scope
from hel.core.adapter import get_adapter
from hel.core.harness import load_harness
from hel.core.types import Attempt, Proposal
from hel.core.util import read_json, write_json
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import evaluate_repeats
from hel.evolution.llm_proposer import LLMProposer
from hel.evolution.round import run_round
from hel.evolution.selection import paired_decision

PRIOR = 2.7955927
BUDGET = 7.20
STAGES = ("gen1", "gen2", "gen3")
# Leave a small margin for unexpected accounting differences. Carry unused dollars forward.
CEILINGS = (2.30, 4.60, 7.15)
GUIDE = """
This is a three-generation experiment. Learn from the prior DEV attempts below.
Preserve the benefits of the highest scoring approach while explicitly repairing
its measured regressions. Use concise conditional rules, preserve the original
behavior for unrelated requests, avoid hardcoding examples or products and keep
token overhead low. Where broad needs regressed, protect breadth and diversity.
Respect dimensions for size-sensitive requests. Return exactly four distinct
mechanisms including a minimal low-cost repair. Avoid repeating a previous patch.
"""


FOLLOWUP = ("gen4", "gen5", "gen6")
FOLLOWUP_PRIOR = 5.7608298
FOLLOWUP_GUIDES = (
    "G4: reduce token cost of G3 prop_710236628ba7. Retain its strong DEV quality.",
    "G5: preserve quality under a tighter cost target, repairing the last DEV losses.",
    "G6: combine the strongest complementary mechanisms observed on DEV.",
)
FOCUS = """
Produce exactly three distinct proposals, each editing at most two files.
Target cost <=1.12x and p95 <=1.08x with no critical losses. Keep diverse
results for broad needs. Preserve size fit, price and stock accuracy. Avoid
hardcoding examples. Prefer brief tool prompts and compact retrieval.
If the parent changed, only propose improvements relative to the current parent.
"""


class Generations(Account):
    def ceiling(self):
        if self.stage in FOLLOWUP:
            return FOLLOWUP_PRIOR - PRIOR + 1.2 * (FOLLOWUP.index(self.stage) + 1)
        if self.stage == "verify":
            return 10 - PRIOR
        return CEILINGS[STAGES.index(self.stage)]

    def reserve(self, req):
        model = req["model"]
        if model not in RATES or len(json.dumps(req, default=str).encode()) > 90000:
            raise SpendLimitReached("Unpriced or oversized request")
        bound = estimate_model_call(req, RATES) + RATES[model][0] * 4096 / 1e6
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior, current = self.db.execute("""SELECT
              total(CASE WHEN stage IN ('search','evolution','orders')
                  THEN coalesce(cost,bound) END),
              total(CASE WHEN stage NOT IN ('search','evolution','orders')
                  THEN coalesce(cost,bound) END)
              FROM calls""").fetchone()
            if self.stage == "verify":
                held = self.db.execute(
                    "SELECT total(coalesce(cost,bound)) FROM calls WHERE stage='verify'"
                ).fetchone()[0]
                if held + bound > 0.6391702:
                    raise SpendLimitReached("Verification budget unavailable")
            if (
                self.stopped
                or abs(prior - PRIOR) > 1e-8
                or current + bound > self.ceiling()
                or current + bound > (10 - PRIOR if self.stage in (*FOLLOWUP, "verify") else BUDGET)
                or prior + current + bound > 10
            ):
                raise SpendLimitReached("Generation budget unavailable")
            return self.db.execute(
                "INSERT INTO calls(stage,model,bound,status) VALUES(?,?,?,?)",
                (self.stage, model, bound, "reserved"),
            ).lastrowid, bound


class Proposer(LLMProposer):
    def __init__(self, client, out, guide=GUIDE):
        super().__init__(SURFACE_GUIDE + guide, client=client)
        self.out = out

    def propose(self, context, count):
        path = self.out / "proposals.json"
        if path.exists():
            return [Proposal.model_validate(p) for p in read_json(path)]
        rows = super().propose(context, count)
        if not rows:
            raise RuntimeError("no proposals received")
        write_json(path, [p.model_dump() for p in rows])
        return rows


def history_for(paths):
    rows = []
    for path in paths:
        for raw in read_json(path):
            a = Attempt.model_validate(raw)
            if a.outcome != "passed DEV" and not a.outcome.startswith(
                ("rejected at dev_smoke:", "rejected at static_gate:")
            ):
                raise ValueError("unverified feedback")
            # Keep recent patches and the DEV breakdown. Bound trace examples and cost.
            rows.append(
                a.model_copy(
                    update={"dev_regressions": a.dev_regressions[:1], "dev_cost_profile": {}}
                )
            )
    return rows[-8:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--through", type=int, choices=(1, 2, 3), default=3)
    parser.add_argument("--continue-g456", action="store_true")
    parser.add_argument("--verify-winner", action="store_true")
    args = parser.parse_args()
    if args.verify_winner and (not args.continue_g456 or args.through != 3):
        parser.error("verification requires all three follow-up generations")
    follow = args.continue_g456
    count = 3 if follow else 4
    os.umask(0o077)
    os.chdir(ROOT)
    os.environ["HEL_ROOT"] = str(ROOT)
    guard = (OUT / "generations.lock").open("a")
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if (
        not (OUT / "account.sqlite").is_file()
        or read_json(OUT / "reconciled.json")["total_usd"] != PRIOR
    ):
        raise ValueError("original pilot receipts missing or changed")
    base = load_harness(ROOT / "harnesses/search-llm-agent")
    if base.sha != BASE:
        raise ValueError("baseline changed")
    gate = load_gate()
    dev = load_dataset("search-v2", "dev")
    selection = load_dataset("search-v2", "selection")
    adapter = get_adapter("search-llm")
    plan = dict(
        baseline=BASE,
        prior_usd=PRIOR,
        budget_usd=BUDGET,
        cumulative_limits=CEILINGS,
        generations=3,
        proposals=4,
        repeats=3,
        dev=dev.describe(),
        selection=selection.describe(),
        gate=gate.model_dump(),
        prices=RATES,
        guide=GUIDE,
        feedback="DEV only, last eight attempts; advance only gate winner, otherwise retain parent",
    )
    path = OUT / "generations.json"
    if path.exists() and read_json(path) != json.loads(json.dumps(plan)):
        raise ValueError("plan drift")
    if not path.exists():
        write_json(path, plan)
    prior = [OUT / "evolution/store/rounds/rnd_af6704f5a470/attempts.json"]
    stages = STAGES
    if follow:
        with sqlite3.connect(f"file:{OUT / 'account.sqlite'}?mode=ro", uri=True) as db:
            total, bad = db.execute("""SELECT total(cost),sum(status!='ok' OR cost IS NULL)
                FROM calls WHERE stage IN
                ('search','evolution','orders','gen1','gen2','gen3')""").fetchone()
        if bad or abs(total - FOLLOWUP_PRIOR) > 1e-8:
            raise ValueError("G1-G3 receipts changed")
        for stage in STAGES:
            previous = OUT / stage
            record = read_json(previous / "complete.json")
            if record["parent"] != BASE or record["decision"]["winner_sha"]:
                raise ValueError("unexpected prior parent")
            prior.append(previous / "store/rounds" / record["round_id"] / "attempts.json")
        stages = FOLLOWUP
        path = OUT / "g456-plan.json"
        plan.update(
            prior_usd=FOLLOWUP_PRIOR,
            budget_usd=4.2391702,
            proposals=count,
            cumulative_limits=[1.2, 2.4, 3.6],
            guide=FOCUS,
            objectives=FOLLOWUP_GUIDES,
            verification="Fresh public SELECTION rerun only if winner, <=0.6391702 USD",
        )
        if path.exists() and read_json(path) != json.loads(json.dumps(plan)):
            raise ValueError("follow-up plan drift")
        if not path.exists():
            write_json(path, plan)
    if not args.live:
        print("No API calls. Initial DEV attempts:", len(history_for(prior)))
        return
    import anthropic

    key = next(
        s.split("=", 1)[1].strip().strip("\"'")
        for s in (ROOT / ".env").read_text().splitlines()
        if s.startswith("ANTHROPIC_API_KEY=")
    )
    client = anthropic.Anthropic(
        api_key=key, base_url="https://api.anthropic.com", max_retries=0, timeout=240
    )
    adapter.max_workers = 48
    if adapter.repeats != 3:
        raise ValueError("repeat count drift")
    for idx, stage in enumerate(stages[: args.through]):
        out = OUT / stage
        out.mkdir(exist_ok=True)
        os.environ["HEL_ARTIFACTS"] = str(out / "store")
        done = out / "complete.json"
        if not done.exists():
            account = Generations(OUT / "account.sqlite", stage)
            adapter.model_fn = model_fn(client, account)

            def parse(_account=account, **req):
                req.pop("fallbacks", None)
                req.pop("betas", None)
                return _account.dispatch(client.beta.messages.parse, req)

            proxy = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
            history = history_for(prior)
            print(stage, base.short_sha, len(history), "DEV attempts", flush=True)
            guide = FOCUS + FOLLOWUP_GUIDES[idx] if follow else GUIDE
            with ledger_scope(
                1.2 * (idx + 1) if follow else CEILINGS[idx], out / f"invocation-{time.time_ns()}"
            ):
                result = run_round(
                    base,
                    dev,
                    selection,
                    Proposer(proxy, out, guide),
                    gate,
                    count=count,
                    history=history,
                )
            write_json(
                done,
                dict(
                    parent=base.sha,
                    round_id=result.round_id,
                    decision=result.decision.model_dump(),
                    cost=account.summary()[stage],
                ),
            )
            print(stage, result.decision.decision, account.summary()[stage], flush=True)
            account.db.close()
        saved = read_json(done)
        if saved["parent"] != base.sha:
            raise ValueError("parent mismatch")
        prior.append(out / "store/rounds" / saved["round_id"] / "attempts.json")
        winner = saved["decision"]["winner_sha"]
        if winner:
            base = load_harness(out / "store/harnesses" / winner)
            if base.sha != winner:
                raise ValueError("snapshot drift")

    if args.verify_winner and base.sha != BASE:
        directory = OUT / "verify"
        directory.mkdir(exist_ok=True)
        if (directory / "complete.json").exists():
            return
        os.environ["HEL_ARTIFACTS"] = str(directory / "store")
        account = Generations(OUT / "account.sqlite", "verify")
        adapter.model_fn = model_fn(client, account)
        original = load_harness(ROOT / "harnesses/search-llm-agent")
        with ledger_scope(0.6391702, directory / f"invocation-{time.time_ns()}"):
            left = evaluate_repeats(original, selection, offset=10)
            right = evaluate_repeats(base, selection, offset=10)
            if any(row.run.status != "ok" for group in left + right for row in group):
                raise RuntimeError("Incomplete verification")
            report = build_report(left, right, selection, deterministic=False)
            decision = paired_decision(report, gate.selection)
            write_json(
                directory / "complete.json",
                dict(
                    report=report.model_dump(), decision=decision, cost=account.summary()["verify"]
                ),
            )
            print("verification", decision, account.summary()["verify"])
        account.db.close()


if __name__ == "__main__":
    main()
