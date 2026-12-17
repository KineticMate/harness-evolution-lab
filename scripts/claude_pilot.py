"""One Claude API pilot. The same on-disk account covers all stages and restarts."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from hel.adapters.search_llm.agent import PRICES, SURFACE_GUIDE
from hel.control.policy import load_gate
from hel.control.spend import SpendLimitReached, estimate_model_call, ledger_scope
from hel.core.adapter import get_adapter
from hel.core.harness import load_harness
from hel.core.types import EvidencePack, Proposal
from hel.core.util import read_json, write_json
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import evaluate, evaluate_repeats
from hel.evolution.llm_proposer import PRICES as PROPOSER_PRICES
from hel.evolution.llm_proposer import LLMProposer
from hel.evolution.patcher import materialize
from hel.evolution.proposer import ProposerContext
from hel.evolution.round import run_round
from hel.evolution.selection import constraint_violations, paired_decision

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts/pilots/claude-10-20261216"
LIMITS = {"search": 2, "evolution": 5, "orders": 2}
TOTAL = 10
RATES = {**PRICES, **PROPOSER_PRICES}
CAND = "d51fdd6ef189f639628990526d286ddd380e37e8e1f5bc5702686d2012080394"
BASE = "3efadd55b14d9e00e92a3a679c7d319a5a56070231a6103c2898c5a58102cea3"


class Account:
    def __init__(self, path, stage):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.stage = stage
        self.db.execute("""CREATE TABLE IF NOT EXISTS calls(
          stage TEXT,model TEXT, bound REAL, cost REAL, input INTEGER, output INTEGER,
          request_id TEXT, status TEXT)""")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.stopped = False

    def summary(self):
        with self.lock:
            return {
                stage: dict(
                    requests=n,
                    usage_usd=round(cost, 9),
                    unresolved_usd=round(total - cost, 9),
                    inputs=i,
                    outputs=o,
                )
                for stage, n, cost, total, i, o in self.db.execute(
                    """SELECT stage,count(*),total(cost),total(coalesce(cost,bound)),
                        total(input),total(output) FROM calls GROUP BY stage"""
                )
            }

    def reserve(self, req):
        model = req["model"]
        if model not in RATES or len(json.dumps(req, default=str).encode()) > 90000:
            raise SpendLimitReached("Unpriced or oversized request")
        bound = estimate_model_call(req, RATES) + RATES[model][0] * 4096 / 1e6
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            all_cost, stage_cost = self.db.execute(
                """SELECT total(coalesce(cost,bound)),
                total(CASE WHEN stage=? THEN coalesce(cost,bound) END) FROM calls""",
                (self.stage,),
            ).fetchone()
            if self.stopped or all_cost + bound > TOTAL or stage_cost + bound > LIMITS[self.stage]:
                raise SpendLimitReached("pilot reservation refused")
            return self.db.execute(
                "INSERT INTO calls(stage,model,bound,status) VALUES(?,?,?,?)",
                (self.stage, model, bound, "reserved"),
            ).lastrowid, bound

    def dispatch(self, fn, req):
        num, bound = self.reserve(req)
        for attempt in range(7):
            try:
                response = fn(**req)
                break
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                if status == 429 and attempt < 6:
                    time.sleep(min(60, 2 ** (attempt + 1)))
                    continue
                with self.lock, self.db:
                    self.stopped = True
                    if status in (400, 401, 403, 404, 429):
                        self.db.execute(
                            "UPDATE calls SET status=?,cost=0 WHERE rowid=?", (str(status), num)
                        )
                raise SpendLimitReached(
                    f"provider stopped: {type(exc).__name__} {status}"
                ) from None
        usage = response.usage
        i, o = usage.input_tokens, usage.output_tokens
        model = req["model"]
        if (
            response.model != model
            or getattr(usage, "cache_creation_input_tokens", 0)
            or getattr(usage, "cache_read_input_tokens", 0)
        ):
            self.stopped = True
            raise SpendLimitReached("unexpected model or cache billing, review required")
        cost = (i * RATES[model][0] + o * RATES[model][1]) / 1e6
        with self.lock, self.db:
            self.db.execute(
                """UPDATE calls SET cost=?,input=?,output=?,request_id=?,status='ok'
                            WHERE rowid=?""",
                (cost, i, o, getattr(response, "_request_id", None), num),
            )
            if cost > bound:
                self.stopped = True
        if self.stopped:
            raise SpendLimitReached("pilot paused")
        return response


def model_fn(client, account):
    def call(req):
        start = time.monotonic()
        result = account.dispatch(client.messages.create, req)
        return dict(
            content=[b.model_dump(mode="json", exclude_none=True) for b in result.content],
            stop_reason=result.stop_reason,
            usage=dict(
                input_tokens=result.usage.input_tokens, output_tokens=result.usage.output_tokens
            ),
            wall_ms=round((time.monotonic() - start) * 1000),
        )

    return call


def paired(out, base, cand):
    for split in ("dev", "selection"):
        d = load_dataset("search-v2", split)
        arms = [[], [], []]
        for r in range(5):
            for i in (0, 1, 2) if r % 2 == 0 else (2, 1, 0):
                rows = evaluate((base, cand, base)[i], d, repeat=r + (5 if i == 2 else 0))
                if any(s.run.status != "ok" for s in rows):
                    raise RuntimeError("incomplete sample")
                arms[i].append(rows)
                print(split, r, i, len(rows), flush=True)
        for name, right in (("paired", arms[1]), ("aa", arms[2])):
            report = build_report(arms[0], right, d, deterministic=False)
            write_json(
                out / f"{split}-{name}.json",
                dict(
                    report=report.model_dump(),
                    constraints=constraint_violations(report, load_gate().selection),
                    decision=paired_decision(report, load_gate().selection)[0]
                    if name == "paired"
                    else None,
                ),
            )


def fill_pool(out, base, proxy):
    # Complete the original pool without exposing outcomes from either comparison.
    (first,) = (OUT / "evolution/store/rounds").glob("*/evidence.json")
    prior = [
        Proposal.model_validate(read_json(p))
        for p in sorted((first.parent / "proposals").glob("prop_*.json"))
    ]
    if not 0 < len(prior) < 5:
        raise ValueError("No missing proposal slots")
    ctx = ProposerContext(
        EvidencePack.model_validate(read_json(first)),
        base.manifest,
        base.sha,
        {rel: base.files[rel] for rel in base.manifest.allowed_mutations},
    )
    guide = (
        SURFACE_GUIDE + "\nFill exactly the remaining slots with distinct alternatives. "
        "Avoid duplicating these already proposed ideas: "
        + json.dumps([p.mechanism for p in prior])
    )
    extra = LLMProposer(guide, client=proxy).propose(ctx, 5 - len(prior))
    merged = prior + extra
    write_json(out / "pool.json", [p.model_dump() for p in merged])
    if len({p.proposal_id for p in merged}) != 5:
        raise ValueError("insufficient distinct proposals")


class FrozenPool:
    name = "claude-pilot-five"
    learns_from_history = False

    def propose(self, context, count):
        pool = [Proposal.model_validate(p) for p in read_json(OUT / "fill/pool.json")]
        if len(pool) != count or any(p.base_harness_sha != context.base_harness_sha for p in pool):
            raise ValueError("frozen pool drift")
        return pool


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=[*LIMITS, "probes", "fill", "finalists", "prefetch"])
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    os.chdir(ROOT)
    os.environ["HEL_ROOT"] = str(ROOT)
    OUT.mkdir(exist_ok=True, parents=True)
    guard = (OUT / ("pilot.lock" if args.stage == "search" else f"{args.stage}.lock")).open("a")
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    base = load_harness(ROOT / "harnesses/search-llm-agent")
    cand = load_harness(ROOT / "artifacts/harnesses" / CAND)
    if base.sha != BASE or cand.sha != CAND:
        raise ValueError("harness changed")
    plan = dict(
        cap=TOTAL,
        limits=LIMITS,
        contingency=1,
        prices=RATES,
        baseline=BASE,
        candidate=CAND,
        orders=load_harness(ROOT / "harnesses/orders-llm-agent").sha,
        splits=[
            load_dataset(k, s).describe()
            for k in ("search-v2", "orders-v3")
            for s in ("dev", "selection")
        ],
        gate=load_gate().model_dump(),
        search_repeats=5,
        proposals=5,
        rounds=1,
        evolution_repeats=3,
        orders_repeats=3,
    )
    path = OUT / "plan.json"
    if path.exists() and read_json(path) != json.loads(json.dumps(plan)):
        raise ValueError("pilot plan drift")
    if not path.exists():
        write_json(path, plan)
    bucket = {
        "probes": "orders",
        "prefetch": "evolution",
        "fill": "evolution",
        "finalists": "evolution",
    }.get(args.stage, args.stage)
    account = Account(OUT / "account.sqlite", bucket)
    print(account.summary(), flush=True)
    if not args.live:
        return
    out = OUT / args.stage
    if (out / "complete.json").exists():
        raise ValueError("stage already completed")
    import anthropic

    key = next(
        s.split("=", 1)[1].strip().strip("\"'")
        for s in (ROOT / ".env").read_text().splitlines()
        if s.startswith("ANTHROPIC_API_KEY=")
    )
    client = anthropic.Anthropic(
        api_key=key, base_url="https://api.anthropic.com", max_retries=0, timeout=150
    )
    adapter = get_adapter("orders-llm" if bucket == "orders" else "search-llm")
    adapter.model_fn = model_fn(client, account)
    if args.stage == "finalists" and not all(
        (OUT / k / "complete.json").exists() for k in ("fill", "evolution", "prefetch")
    ):
        raise ValueError("finish generation and initial evaluation first")
    store = OUT / "evolution" if args.stage in ("finalists", "prefetch") else out
    os.environ["HEL_ARTIFACTS"] = str(store / "store")
    out.mkdir(exist_ok=True)
    try:
        with ledger_scope(LIMITS[bucket], out / f"invocation-{time.time_ns()}"):
            if args.stage == "prefetch":
                # DEV only for the extra candidates, with the same samples reused in ranking.
                proposals = [Proposal.model_validate(p) for p in read_json(OUT / "fill/pool.json")]
                prior = {p.stem for p in (store / "store/rounds").glob("*/proposals/prop_*.json")}
                if len(prior) != 3 or len(proposals) != 5:
                    raise ValueError("unexpected proposal pool")
                for prop in proposals:
                    if prop.proposal_id not in prior:
                        c = materialize(base, prop)
                        if c.ok and c.harness is not None:
                            evaluate_repeats(c.harness, load_dataset("search-v2", "dev"))
            elif args.stage == "search":
                paired(out, base, cand)
            elif args.stage == "probes":
                from claude_order_probes import run as probes

                probes(out / "results")
            elif args.stage == "orders":
                from claude_orders_pilot import run

                run(out / "results")
            else:

                def parse(**req):
                    req.pop("fallbacks", None)
                    req.pop("betas", None)
                    return account.dispatch(client.beta.messages.parse, req)

                proxy = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
                if args.stage == "fill":
                    fill_pool(out, base, proxy)
                    write_json(out / "complete.json", account.summary())
                    return
                rr = run_round(
                    base,
                    load_dataset("search-v2", "dev"),
                    load_dataset("search-v2", "selection"),
                    FrozenPool()
                    if args.stage == "finalists"
                    else LLMProposer(SURFACE_GUIDE, client=proxy),
                    load_gate(),
                    count=5,
                )
                write_json(out / "round.json", rr.decision.model_dump())
        write_json(out / "complete.json", account.summary())
    finally:
        write_json(OUT / "cost.json", account.summary())
        print(account.summary(), flush=True)


if __name__ == "__main__":
    main()
