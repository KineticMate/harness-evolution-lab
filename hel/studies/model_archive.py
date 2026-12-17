"""Read-only, aggregate-only replay of the December 2026 pilot model comparisons."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from hel.core.types import ReplayCapsule, RunRecord, Task
from hel.core.util import canonical_json, read_json, sha256_text
from hel.evaluation.datasets import load_dataset
from hel.evaluation.scorers import score_run
from hel.evaluation.statistics import percentile
from hel.studies import payment_replies

SEARCH_PLAN = "17f1277c63a5a8cb4f20c18e004b36fd0d8f03eba3756ae4965a85e2f1cfdf6c"
HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
# Integer units of USD 0.0000001 per token. These are frozen historical rates.
RATES = {HAIKU: (1, 5), SONNET: (20, 100), OPUS: (40, 200)}
SCALE = 10_000_000
Usage = tuple[int, int]


def _price(model: str, tokens: Usage) -> int:
    if model not in RATES or any(type(n) is not int or n < 0 for n in tokens):
        raise ValueError("Unknown rate or invalid token count")
    i, o = RATES[model]
    return tokens[0] * i + tokens[1] * o


def _receipts(
    path: Path, models: dict[str, str]
) -> tuple[dict[str, Counter[Usage]], dict[str, Any]]:
    """Check all receipts once. Keep optimization outside recurring cell cost."""
    seen: set[str] = set()
    usage: dict[str, Counter[Usage]] = defaultdict(Counter)
    spend: Counter[str] = Counter()
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        for stage, model, rid, status, i, o, cost in db.execute(
            "SELECT stage, model, request_id, status, input, output, cost FROM calls"
        ):
            if not isinstance(rid, str) or not rid.strip() or rid in seen or status != "ok":
                raise ValueError("Duplicate, missing or incomplete receipt")
            seen.add(rid)
            units = _price(model, (i, o))
            if not isinstance(cost, float | int) or not abs(cost - units / SCALE) < 1e-10:
                raise ValueError("Receipt price mismatch")
            if stage in models:
                if model != models[stage]:
                    raise ValueError("Wrong model for comparison cell")
                usage[stage][i, o] += 1
                role = "comparison_execution"
            elif stage in ("search", "orders") and model == HAIKU:
                role = "prior_baseline"
            elif stage in ("evolution", *(f"gen{n}" for n in range(1, 7))) and model in (
                HAIKU,
                OPUS,
            ):
                role = "optimization_proposal" if model == OPUS else "optimization_evaluation"
            else:
                raise ValueError("Unrecognized pilot stage or model")
            spend[role] += units
    if set(usage) != set(models):
        raise ValueError("Missing comparison receipts")
    return usage, {
        "receipt_count": len(seen),
        "roles_usd": {role: value / SCALE for role, value in spend.items()},
        "ledger_usd": sum(spend.values()) / SCALE,
    }


def _trace(path: Path, model: str, calls: int) -> tuple[Counter[Usage], int, int]:
    tokens: Counter[Usage] = Counter()
    wait = tools = 0
    for line in path.read_text().splitlines():
        entry = json.loads(line)
        if entry["tool"] != "model":
            if entry["cost_units"] != 0:
                raise ValueError("Unpriced tool cost")
            tools += 1
            continue
        out = entry["output"]
        usage = out["usage"]
        if entry["args"]["model"] != model or set(usage) != {"input_tokens", "output_tokens"}:
            raise ValueError("Unexpected model or cache terms")
        pair = usage["input_tokens"], usage["output_tokens"]
        if not abs(_price(model, pair) / SCALE - entry["cost_units"]) < 1e-10:
            raise ValueError("Trace price mismatch")
        if type(out["wall_ms"]) is not int or out["wall_ms"] < 0:
            raise ValueError("Missing model duration")
        tokens[pair] += 1
        wait += out["wall_ms"]
    if not tokens or tokens.total() + tools != calls:
        raise ValueError("Incomplete trace")
    return tokens, wait, tools


def _cell(
    folder: Path,
    sha: str,
    model: str,
    receipts: Counter[Usage],
    tasks: dict[str, Task],
    repeats: int,
    reply: dict[str, Any] | None,
) -> dict[str, Any]:
    seen: set[str] = set()
    durations: list[float] = []
    calls: Counter[Usage] = Counter()
    passes = tools = 0
    runs = folder / "store/runs"
    search = reply is None
    pattern = "repeat-*.json" if search else "batch-*.json"
    expected = (
        {f"repeat-{i}.json" for i in range(repeats)}
        if search
        else {f"batch-{i}.json" for i in range(0, len(tasks), 3)}
    )
    if {p.name for p in folder.glob(pattern)} != expected:
        raise ValueError("Missing or unexpected observation block")
    blocks = [read_json(folder / name) for name in sorted(expected)]
    for block in blocks if search else [sum(blocks, [])]:
        if Counter(row["task"] for row in block) != Counter(tasks.keys()):
            raise ValueError("Unpaired task observations")
        for row in block:
            task, rid = tasks[row["task"]], row["run"]
            if not re.fullmatch(r"run_[a-f0-9]{12}", rid) or rid in seen:
                raise ValueError("Invalid run ID")
            seen.add(rid)
            path = runs / rid
            record = RunRecord.model_validate(read_json(path / "run.json"))
            capsule = ReplayCapsule.model_validate(read_json(path / "capsule.json"))
            if not (
                record.run_id == capsule.run_id == rid
                and record.task_id == task.id
                and record.harness_sha == capsule.harness_sha == sha
                and record.status == capsule.recorded_status == "ok"
                and record.mode == "fresh"
                and record.live_tool_calls == record.tool_calls
                and capsule.recorded_output == record.output
                and record.output is not None
                and capsule.fixture_sha == record.fixture_sha
                and capsule.trace_id == record.trace_id
                and capsule.fixture_id == ("search-v2" if search else "orders-pl-new")
                and capsule.task_input == task.to_input()
            ):
                raise ValueError("Mismatched or censored run")
            if search and score_run(task, record).success is not row["success"]:
                raise ValueError("Action result mismatch")
            passes += int(row["success"])
            tokens, wait, local = _trace(path / "cassette.jsonl", model, record.tool_calls)
            tools += local
            calls.update(tokens)
            durations.append(wait)
    if {p.name for p in runs.iterdir() if p.is_dir()} != seen or calls != receipts:
        raise ValueError("Unmatched run directory or receipt usage")
    price = sum(_price(model, pair) * n for pair, n in calls.items()) / SCALE
    return dict(
        harness_sha=sha,
        model=model,
        observations=len(seen),
        repeats=repeats,
        families=len({task.family_id for task in tasks.values()}),
        action_passes=passes,
        reply_statuses=reply["statuses"] if reply else None,
        reply_coverage_count=reply["coverage_count"] if reply else None,
        model_requests=calls.total(),
        local_tool_calls=tools,
        input_tokens=sum(i * n for (i, _), n in calls.items()),
        output_tokens=sum(o * n for (_, o), n in calls.items()),
        usage_usd=price,
        usd_per_observation=round(price / len(seen), 9),
        model_wall_ms={str(q): round(percentile(durations, q / 100), 2) for q in (50, 95, 100)},
    )


def audit(root: Path) -> dict[str, Any]:
    plan = read_json(root / "hs-plan.json")
    if sha256_text(canonical_json(plan)) != SEARCH_PLAN:
        raise ValueError("Unexpected search plan")
    dataset = load_dataset("search-v2", "selection")
    if dataset.describe() != plan["dataset"]:
        raise ValueError("Search dataset changed")
    by_id = {t.id: t for t in dataset.tasks}
    search = {key: by_id[key] for key in plan["task_ids"]}
    replies = payment_replies.audit(root)
    orders = read_json(root / "oh-plan.json")
    order_tasks = {t["id"]: Task.model_validate(t) for t in orders["dataset"]}
    arms = {**plan["arms"], **orders["arms"]}
    models = {k: HAIKU if k.split("_")[1] == "h" else SONNET for k in arms}
    receipts, ledger = _receipts(root / "account.sqlite", models)
    cells = {}
    for key, sha in arms.items():
        is_search = key in plan["arms"]
        cells[key] = _cell(
            root / key,
            sha,
            models[key],
            receipts[key],
            search if is_search else order_tasks,
            plan["repeats"] if is_search else 1,
            None if is_search else replies["arms"][key],
        )
    prior = ledger["ledger_usd"] - ledger["roles_usd"]["comparison_execution"]
    search_spend = sum(cells[k]["usage_usd"] for k in plan["arms"])
    if abs(prior - plan["prior"]) > 1e-9 or abs(prior + search_spend - orders["prior"]) > 1e-9:
        raise ValueError("Missing or unexpected earlier pilot receipts")
    return dict(
        schema="model-archive-v1",
        pricing_date="2026-12-16",
        plans=[SEARCH_PLAN, replies["plan_sha"]],
        split="selection",
        reply_profile=replies["profile"],
        cells=cells,
        ledger=ledger,
        recommendation="ABSTAIN",
        limitations=[
            "Retrospective study. No predeclared non-inferiority or noise clearance.",
            "Reply calibration failed. Order contradictions are review signals.",
            "IDs unique in ledger. Cassettes match by stage, model and token multiset only.",
            "USD estimates from usage. Local compute, human review and taxes excluded.",
            "Per-run model wall time excludes orchestration and local tools.",
            "Pilot client disabled automatic retries and rejected billed cache usage.",
        ],
    )
