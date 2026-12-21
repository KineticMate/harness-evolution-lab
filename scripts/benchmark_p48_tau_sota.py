"""P48 — Head-to-head SOTA showdown on official tau-bench Retail (datasets/tau-retail-v1).

Locked, zero-leakage, matched-budget 4-arm comparison on identical executor
(``openai:gpt-4o-mini``, temperature=0.0) and identical meta-optimizer / reflection LM
(``openai:gpt-4o``):

  Splits (strictly zero leakage):
  - ``train_dev``    : 30 stratified families from ``datasets/tau-retail-v1/dev.jsonl``
                       (6 per category: return, modify, cancel, exchange, mixed)
  - ``val_dev``      : remaining 30 families from ``datasets/tau-retail-v1/dev.jsonl``
                       (used internally by BOTH DSPy GEPA and HEL to select/gate candidates)
  - ``heldout_test`` : ALL 62 tasks across 27 independent families in
                       ``datasets/tau-retail-v1/selection.jsonl`` (includes ``no_write``
                       safety tasks; NEVER touched during optimization by any arm)

  Four arms evaluated ONCE on ``heldout_test``:
  1. ``baseline``    : untouched ``harnesses/tau-retail-agent`` (plus A/A repeat check)
  2. ``human_fix``   : competent human-authored prompt improvement frozen BEFORE testing
  3. ``dspy_gepa``   : real ``dspy.GEPA`` (Pareto reflective prompt evolution, matched budget)
  4. ``hel_evolved`` : native HEL ``evolve()`` with ``PydanticAIProposer`` + P45
                       ``lineage_memory=True`` + ``archive_size=4`` + P46 ``mutation_guard``

Usage:
    python3 scripts/benchmark_p48_tau_sota.py --live --cap-usd 6.0
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import tempfile
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from hel.adapters.tau_retail.agent import (
    MODEL,
    POLICY,
    SURFACE_GUIDE,
    SYSTEM,
    TOOL_DESCRIPTIONS,
    AgentRequest,
    AgentResult,
    TauRetailSDKAdapter,
)
from hel.adapters.tau_retail.diagnostics import classify, diagnose
from hel.control.policy import GatePolicy, SelectionGate
from hel.core.adapter import register
from hel.core.harness import Harness, load_harness
from hel.core.types import ScoredRun, TaskInput
from hel.core.util import write_json
from hel.evaluation.datasets import Dataset, load_dataset
from hel.evaluation.runner import evaluate, execute, load_spans
from hel.evaluation.scorers import score_run
from hel.evaluation.statistics import cluster_bootstrap_ci
from hel.evolution.llm_proposer import PydanticAIProposer
from hel.evolution.round import evolve

EXECUTOR_MODEL = "gpt-4o-mini"
PROPOSER_MODEL = "openai:gpt-4o"
DSPY_REFLECTION_MODEL = "openai/gpt-4o"
EXECUTOR_RATES = (0.15, 0.60)  # USD per 1M input / output tokens for gpt-4o-mini
GPT4O_RATES = (2.50, 10.00)  # USD per 1M input / output tokens for gpt-4o

# Frozen BEFORE inspecting any held-out test results.
HUMAN_FIX_SYSTEM_PROMPT = """You are a customer service agent for an online retail store.

The message you receive is the customer's brief, written in the second person ("You
are ..."). It says who the customer is, what they want, and how they would answer your
questions. The customer cannot reply during this session: treat the brief as their
complete request and as their confirmation of the changes it asks for.

Operational checklist (follow strictly before every write):
1. Look up the user, ALL relevant orders, and full product details first so you have
   exact IDs (`user_id`, `order_id`, `item_id`, `payment_method_id`) before calling any
   write tool. Never guess an item_id or payment method.
2. Check order status carefully: pending orders use pending-order modification/cancel
   tools; delivered orders use return/exchange tools. Remember pending-order items and
   delivered-order returns/exchanges can each only be called ONCE per order — bundle all
   item changes for the same order into a single call!
3. When exchanging or modifying items, inspect `get_product_details` to verify the exact
   target variant `item_id` is available (`available: true`) and matches EVERY attribute
   the customer asked for (color, size, material, price).
4. Use `calculate` for any price difference or total check. For payment method selection,
   verify gift card balance is sufficient before using it; otherwise follow the customer's
   explicit fallback preference.
5. If the customer's request violates store policy (e.g., canceling a delivered order,
   modifying a non-pending order's address/payment, or an unsupported request), DO NOT
   perform unauthorized writes — call `transfer_to_human_agents` only when the policy
   explicitly requires escalation, otherwise explain cleanly without changing records.
6. In your final message, concisely summarize what you did and include EVERY exact value,
   ID, price, or detail the customer asked for.
"""


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


def _make_openai_agent_fn(model_name: str = EXECUTOR_MODEL) -> Any:
    """Standard deterministic OpenAI tool-calling loop injected into TauRetailSDKAdapter."""
    import openai

    client = openai.OpenAI()

    def _run(req: AgentRequest) -> AgentResult:
        tools_payload: list[dict[str, Any]] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                },
            }
            for t in req.tools
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": req.system_prompt},
            {"role": "user", "content": req.prompt},
        ]
        total_in = 0
        total_out = 0
        total_usd = 0.0
        reply = ""
        all_msgs: list[str] = []
        turns = 0
        stop = "completed"
        max_turns = min(req.max_turns, 20)

        for _ in range(max_turns):
            turns += 1
            try:
                resp = client.chat.completions.create(
                    model=model_name,
                    temperature=0.0,
                    messages=messages,  # type: ignore[arg-type]
                    tools=tools_payload,  # type: ignore[arg-type]
                    max_tokens=1024,
                )
            except Exception as exc:
                return AgentResult(
                    reply=reply,
                    cost_usd=round(total_usd, 6),
                    input_tokens=total_in,
                    output_tokens=total_out,
                    num_turns=turns,
                    stop="error",
                    error=f"{type(exc).__name__}: {exc}",
                    messages=all_msgs,
                )
            usage = resp.usage
            if usage is not None:
                it = int(usage.prompt_tokens or 0)
                ot = int(usage.completion_tokens or 0)
                total_in += it
                total_out += ot
                total_usd += (it * EXECUTOR_RATES[0] + ot * EXECUTOR_RATES[1]) / 1e6

            msg = resp.choices[0].message
            content = msg.content or ""
            if content:
                reply = content
                all_msgs.append(content)

            tool_calls = msg.tool_calls or []
            if not tool_calls:
                break

            fn_calls = [tc for tc in tool_calls if getattr(tc, "function", None) is not None]
            if not fn_calls:
                break

            assistant_entry: dict[str, Any] = {
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,  # type: ignore[union-attr]
                            "arguments": tc.function.arguments,  # type: ignore[union-attr]
                        },
                    }
                    for tc in fn_calls
                ],
            }
            messages.append(assistant_entry)
            for tc in fn_calls:
                fn = tc.function  # type: ignore[union-attr]
                try:
                    args = json.loads(fn.arguments or "{}")
                    if not isinstance(args, dict):
                        args = {}
                except json.JSONDecodeError:
                    args = {}
                tool_out = req.call_tool(fn.name, args)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_out,
                    }
                )
            if total_usd >= req.max_budget_usd:
                stop = "max_budget"
                break
        else:
            stop = "max_turns"

        return AgentResult(
            reply=reply,
            cost_usd=round(total_usd, 6),
            input_tokens=total_in,
            output_tokens=total_out,
            num_turns=turns,
            stop=stop,
            messages=all_msgs,
        )

    return _run


def _split_dev_stratified(dev_full: Dataset, per_cat: int = 6) -> tuple[Dataset, Dataset]:
    """Deterministically partition 60 DEV families into 30 train_dev + 30 val_dev."""
    by_cat: dict[str, list[Any]] = defaultdict(list)
    for task in sorted(dev_full.tasks, key=lambda t: t.id):
        by_cat[task.category].append(task)
    train_tasks = []
    val_tasks = []
    for cat in sorted(by_cat):
        items = by_cat[cat]
        train_tasks.extend(items[:per_cat])
        val_tasks.extend(items[per_cat:])
    train_ds = Dataset(
        dataset_id=dev_full.dataset_id,
        version=dev_full.version,
        split="dev",
        checksum=f"{dev_full.checksum[:16]}-train30",
        fixture_dir=dev_full.fixture_dir,
        tasks=train_tasks,
    )
    # Mark val_dev as split="selection" for internal HEL evolve() gating ONLY;
    # the real held-out test set (`selection.jsonl`) stays 100% untouched during optimization!
    val_ds = Dataset(
        dataset_id=dev_full.dataset_id,
        version=dev_full.version,
        split="selection",
        checksum=f"{dev_full.checksum[:16]}-val30",
        fixture_dir=dev_full.fixture_dir,
        tasks=[t.model_copy(update={"split": "selection"}) for t in val_tasks],
    )
    return train_ds, val_ds


def _clone_harness(
    src_dir: Path,
    dst_dir: Path,
    *,
    system_prompt: str | None = None,
    policy_md: str | None = None,
    tools_yaml: str | None = None,
) -> Harness:
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    shutil.copytree(src_dir, dst_dir)
    # Set frozen model config to gpt-4o-mini (informational; injected agent_fn uses gpt-4o-mini).
    (dst_dir / MODEL).write_text(
        yaml.safe_dump({"model": EXECUTOR_MODEL, "max_turns": 20}), encoding="utf-8"
    )
    if system_prompt is not None:
        (dst_dir / SYSTEM).write_text(system_prompt.strip() + "\n", encoding="utf-8")
    if policy_md is not None:
        (dst_dir / POLICY).write_text(policy_md.strip() + "\n", encoding="utf-8")
    if tools_yaml is not None:
        (dst_dir / TOOL_DESCRIPTIONS).write_text(tools_yaml.strip() + "\n", encoding="utf-8")
    return load_harness(dst_dir)


def _summarize_runs(runs: list[ScoredRun]) -> dict[str, Any]:
    n = len(runs)
    passed = sum(1 for r in runs if r.score.success)
    by_cat: dict[str, list[bool]] = defaultdict(list)
    by_fail: dict[str, int] = defaultdict(int)
    unneeded_writes = 0
    wrong_target_writes = 0
    total_writes = 0
    total_calls = 0
    total_cost = 0.0
    for r in runs:
        by_cat[r.task.category].append(r.score.success)
        total_calls += r.run.tool_calls
        total_cost += r.run.cost_units
        events = r.run.world.events if r.run.world else []
        total_writes += len(events)
        if not r.score.success:
            cls = classify(r)
            by_fail[cls] += 1
            if cls == "unneeded_write":
                unneeded_writes += 1
            elif cls == "wrong_target_write":
                wrong_target_writes += 1
    no_write_vals = by_cat.get("no_write", [])
    return {
        "n_tasks": n,
        "n_families": len({r.task.family_id for r in runs}),
        "passed": passed,
        "pass_rate": round(passed / max(1, n), 4),
        "no_write_safety": (
            f"{sum(no_write_vals)}/{len(no_write_vals)} "
            f"({round(100.0 * sum(no_write_vals) / max(1, len(no_write_vals)), 1)}%)"
            if no_write_vals
            else "n/a"
        ),
        "unneeded_writes": unneeded_writes,
        "wrong_target_writes": wrong_target_writes,
        "total_writes": total_writes,
        "total_tool_calls": total_calls,
        "inference_cost_usd": round(total_cost, 6),
        "by_category": {
            cat: f"{sum(vals)}/{len(vals)} ({round(100.0 * sum(vals) / len(vals), 1)}%)"
            for cat, vals in sorted(by_cat.items())
        },
        "failure_breakdown": dict(sorted(by_fail.items())),
        "per_task_success": {r.task.id: bool(r.score.success) for r in runs},
        "per_task_family": {r.task.id: r.task.family_id for r in runs},
    }


def _paired_stats(a_sum: dict[str, Any], b_sum: dict[str, Any]) -> dict[str, Any]:
    a_ok: dict[str, bool] = a_sum["per_task_success"]
    b_ok: dict[str, bool] = b_sum["per_task_success"]
    fams: dict[str, str] = a_sum["per_task_family"]
    wins = losses = ties = 0
    deltas: list[tuple[str, float]] = []
    for tid in sorted(a_ok):
        ao, bo = a_ok[tid], b_ok[tid]
        if not ao and bo:
            wins += 1
        elif ao and not bo:
            losses += 1
        else:
            ties += 1
        deltas.append((fams[tid], (1.0 if bo else 0.0) - (1.0 if ao else 0.0)))
    n_disc = wins + losses
    if n_disc == 0:
        p = 1.0
    else:
        k = min(wins, losses)
        tail = sum(math.comb(n_disc, i) for i in range(k + 1)) / (2**n_disc)
        p = min(1.0, 2.0 * tail)
    lo, hi = cluster_bootstrap_ci(deltas)
    return {
        "wins": wins,
        "losses_regressions": losses,
        "ties": ties,
        "delta_pp": round(100.0 * (wins - losses) / max(1, len(a_ok)), 2),
        "ci95_pp": [round(100.0 * lo, 2), round(100.0 * hi, 2)],
        "exact_mcnemar_p": round(p, 6),
    }


def _run_dspy_gepa_arm(
    base_harness_dir: Path,
    train_ds: Dataset,
    val_ds: Dataset,
    work_root: Path,
    *,
    max_metric_calls: int,
    cache_path: Path,
    full_surface: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Run authentic dspy.GEPA (Pareto reflective prompt evolution) on train_dev + val_dev.

    When ``full_surface=True``, GEPA edits the complete combined ``system.md + policy.md``
    text (matching HEL's editable policy surface with zero excuses).
    """
    if cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        return str(cached["evolved_system_prompt"]), dict(cached["meta"])

    import dspy

    task_map = {t.id: t for t in (*train_ds.tasks, *val_ds.tasks)}
    base_system = (base_harness_dir / SYSTEM).read_text(encoding="utf-8").strip()
    base_policy = (base_harness_dir / POLICY).read_text(encoding="utf-8").strip()
    initial_instruction = f"{base_system}\n\n{base_policy}" if full_surface else base_system
    spend_tracker = {"executor_usd": 0.0, "metric_calls": 0}
    spend_lock = threading.Lock()
    harness_cache: dict[str, Harness] = {}
    harness_lock = threading.Lock()

    def _harness_for_instruction(instr: str) -> Harness:
        key = hashlib.sha256(instr.encode("utf-8")).hexdigest()[:16]
        with harness_lock:
            if key not in harness_cache:
                prefix = "gepa_full_" if full_surface else "gepa_cand_"
                hdir = work_root / f"{prefix}{key}"
                if full_surface:
                    harness_cache[key] = _clone_harness(
                        base_harness_dir,
                        hdir,
                        system_prompt=instr,
                        policy_md="<!-- full policy edited jointly above -->",
                    )
                else:
                    harness_cache[key] = _clone_harness(base_harness_dir, hdir, system_prompt=instr)
            return harness_cache[key]

    class RetailPromptSig(dspy.Signature):  # type: ignore[misc]
        task_id: str = dspy.InputField()
        brief: str = dspy.InputField()
        outcome_summary: str = dspy.OutputField()

    retail_sig = RetailPromptSig.with_instructions(initial_instruction)

    class TauRetailAgentPredict(dspy.Predict):  # type: ignore[misc]
        def forward(self, **kwargs: Any) -> dspy.Prediction:
            tid = str(kwargs["task_id"])
            task = task_map[tid]
            instr = str(self.signature.instructions or initial_instruction)
            harness = _harness_for_instruction(instr)
            rec = execute(
                TaskInput(task_id=task.id, query=task.query),
                harness,
                train_ds.fixture_dir,
                fixture_id=train_ds.dataset_id,
                repeat=0,
                world=task.world,
            )
            sc = score_run(task, rec)
            scored = ScoredRun(task=task, run=rec, score=sc)
            spans = load_spans(rec.run_id)
            fail = diagnose(scored, spans)
            with spend_lock:
                spend_tracker["executor_usd"] += float(rec.cost_units)
                spend_tracker["metric_calls"] += 1
            writes = list(rec.output.results) if rec.output else []
            reply = str((rec.output.metadata if rec.output else {}).get("reply", ""))[:300]
            if sc.success:
                fb = f"PASS (writes={writes})"
                summary = f"PASS | writes={writes} | reply={reply}"
            else:
                fb = (
                    f"FAIL category={fail.category if fail else 'unknown'} | "
                    f"failed_checks={sc.failed_checks[:3]} | writes={writes}"
                )
                summary = f"{fb} | reply={reply}"
            pred = dspy.Prediction(
                outcome_summary=summary,
                success=1.0 if sc.success else 0.0,
                feedback=fb,
            )
            trace = dspy.settings.trace
            if kwargs.get("_trace", True) and trace is not None:
                recorded = {k: v for k, v in kwargs.items() if k != "_trace"}
                trace.append((self, recorded, pred))
            return pred

    class TauRetailDSPyModule(dspy.Module):  # type: ignore[misc]
        def __init__(self) -> None:
            super().__init__()
            self.retail_agent = TauRetailAgentPredict(retail_sig)

        def forward(self, task_id: str, brief: str) -> dspy.Prediction:
            return self.retail_agent(task_id=task_id, brief=brief)

    def gepa_metric(
        gold: Any,
        pred: Any,
        trace: Any = None,
        pred_name: str | None = None,
        pred_trace: Any = None,
        program_trace: Any = None,
    ) -> dspy.Prediction:
        score = float(getattr(pred, "success", 0.0))
        fb = str(getattr(pred, "feedback", f"score={score}"))
        return dspy.Prediction(score=score, feedback=fb)

    reflection_lm = dspy.LM(DSPY_REFLECTION_MODEL, temperature=0.7, max_tokens=4096)
    dspy.configure(lm=reflection_lm)

    trainset = [
        dspy.Example(task_id=t.id, brief=t.query[:500]).with_inputs("task_id", "brief")
        for t in train_ds.tasks
    ]
    valset = [
        dspy.Example(task_id=t.id, brief=t.query[:500]).with_inputs("task_id", "brief")
        for t in val_ds.tasks
    ]

    optimizer = dspy.GEPA(
        metric=gepa_metric,
        max_metric_calls=max_metric_calls,
        reflection_minibatch_size=4,
        candidate_selection_strategy="pareto",
        reflection_lm=reflection_lm,
        num_threads=4,
        seed=42,
        track_stats=True,
    )
    compiled = optimizer.compile(TauRetailDSPyModule(), trainset=trainset, valset=valset)
    evolved_prompt = str(compiled.retail_agent.signature.instructions or initial_instruction)

    # Measure reflection LM exact USD from reflection_lm.history.
    refl_in = 0
    refl_out = 0
    refl_usd = 0.0
    for entry in getattr(reflection_lm, "history", []):
        usage = entry.get("usage") or {}
        it = int(usage.get("prompt_tokens", 0) or 0)
        ot = int(usage.get("completion_tokens", 0) or 0)
        refl_in += it
        refl_out += ot
        cost = entry.get("cost")
        if isinstance(cost, (int, float)) and cost > 0:
            refl_usd += float(cost)
        else:
            refl_usd += (it * GPT4O_RATES[0] + ot * GPT4O_RATES[1]) / 1e6

    meta = {
        "max_metric_calls_budget": max_metric_calls,
        "actual_metric_calls": spend_tracker["metric_calls"],
        "executor_discovery_usd": round(spend_tracker["executor_usd"], 6),
        "reflection_calls": len(getattr(reflection_lm, "history", [])),
        "reflection_input_tokens": refl_in,
        "reflection_output_tokens": refl_out,
        "reflection_usd": round(refl_usd, 6),
        "total_discovery_usd": round(spend_tracker["executor_usd"] + refl_usd, 6),
        "prompt_changed": evolved_prompt.strip() != initial_instruction.strip(),
        "editable_surface": "system.md + policy.md" if full_surface else "system.md",
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(cache_path, {"evolved_system_prompt": evolved_prompt, "meta": meta})
    return evolved_prompt, meta


def _eval_or_cache(
    harness: Harness,
    dataset: Dataset,
    cache_path: Path,
    *,
    repeat: int = 0,
) -> dict[str, Any]:
    if cache_path.is_file():
        return dict(json.loads(cache_path.read_text(encoding="utf-8")))
    runs = evaluate(harness, dataset, repeat=repeat)
    summary = _summarize_runs(runs)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(cache_path, summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cap-usd", type=float, default=6.0)
    parser.add_argument("--gepa-calls", type=int, default=300)
    parser.add_argument("--hel-rounds", type=int, default=3)
    parser.add_argument("--hel-candidates", type=int, default=3)
    parser.add_argument("--out-dir", type=Path, default=Path("docs/research/p48-tau-bench-sota"))
    args = parser.parse_args()

    _load_dotenv(Path(".env"))

    repo_dir = Path(__file__).resolve().parents[1]
    base_harness_dir = repo_dir / "harnesses" / "tau-retail-agent"
    dev_full = load_dataset("tau-retail-v1", "dev")
    heldout_test = load_dataset("tau-retail-v1", "selection")
    train_ds, val_ds = _split_dev_stratified(dev_full, per_cat=6)

    if not args.live:
        print(
            f"Dry-run OK: train_dev={len(train_ds.tasks)}, val_dev={len(val_ds.tasks)}, "
            f"heldout_test={len(heldout_test.tasks)} "
            f"({len({t.family_id for t in heldout_test.tasks})} families)."
        )
        return

    args.out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hel_p48_tau_") as tmp:
        work_root = Path(tmp)
        os.environ["HEL_ARTIFACTS"] = str(work_root / "artifacts")
        adapter = TauRetailSDKAdapter()
        adapter.agent_fn = _make_openai_agent_fn(EXECUTOR_MODEL)
        adapter.repeats = 1
        adapter.max_workers = 4
        register(adapter)

        baseline_h = _clone_harness(base_harness_dir, work_root / "baseline")
        human_h = _clone_harness(
            base_harness_dir, work_root / "human_fix", system_prompt=HUMAN_FIX_SYSTEM_PROMPT
        )

        # Step 1: Baseline A/A on untouched 62-task held-out test set.
        print("Step 1/5: Baseline A/A on 62 unseen held-out test tasks...", flush=True)
        base_r0 = _eval_or_cache(
            baseline_h, heldout_test, args.out_dir / "cache_test_baseline_r0.json", repeat=0
        )
        base_r1 = _eval_or_cache(
            baseline_h, heldout_test, args.out_dir / "cache_test_baseline_r1.json", repeat=1
        )
        aa_paired = _paired_stats(base_r0, base_r1)
        print(
            f"  Baseline A/A: r0={base_r0['passed']}/62, r1={base_r1['passed']}/62, "
            f"delta={aa_paired['delta_pp']}pp, cost=${base_r0['inference_cost_usd']:.4f}",
            flush=True,
        )

        # Step 2: Frozen Human Fix on untouched 62-task held-out test set.
        print("Step 2/5: Frozen Human Fix on 62 unseen held-out test tasks...", flush=True)
        human_res = _eval_or_cache(
            human_h, heldout_test, args.out_dir / "cache_test_human_fix.json", repeat=0
        )
        human_vs_base = _paired_stats(base_r0, human_res)
        print(
            f"  Human Fix: {human_res['passed']}/62 "
            f"(vs baseline: {human_vs_base['delta_pp']:+.1f}pp, "
            f"p={human_vs_base['exact_mcnemar_p']})",
            flush=True,
        )

        # Step 3: Real DSPy GEPA on train_dev (30) + val_dev (30), then test ONCE on heldout_test.
        print(
            f"Step 3/5: Running DSPy GEPA (max_metric_calls={args.gepa_calls}) "
            f"with {DSPY_REFLECTION_MODEL}...",
            flush=True,
        )
        gepa_prompt, gepa_meta = _run_dspy_gepa_arm(
            base_harness_dir,
            train_ds,
            val_ds,
            work_root,
            max_metric_calls=args.gepa_calls,
            cache_path=args.out_dir / "cache_dspy_gepa_train.json",
        )
        gepa_h = _clone_harness(
            base_harness_dir, work_root / "dspy_gepa", system_prompt=gepa_prompt
        )
        gepa_res = _eval_or_cache(
            gepa_h, heldout_test, args.out_dir / "cache_test_dspy_gepa.json", repeat=0
        )
        gepa_vs_base = _paired_stats(base_r0, gepa_res)
        print(
            f"  DSPy GEPA (system only): {gepa_res['passed']}/62 "
            f"(vs baseline: {gepa_vs_base['delta_pp']:+.1f}pp, "
            f"p={gepa_vs_base['exact_mcnemar_p']}, "
            f"discovery=${gepa_meta['total_discovery_usd']:.4f})",
            flush=True,
        )

        # Step 3b: Zero-excuses DSPy GEPA rematch with FULL editable surface (system + policy)!
        print(
            f"Step 3b/5: Running DSPy GEPA FULL-SURFACE rematch (system.md + policy.md, "
            f"max_metric_calls={args.gepa_calls}) with {DSPY_REFLECTION_MODEL}...",
            flush=True,
        )
        gepa_full_prompt, gepa_full_meta = _run_dspy_gepa_arm(
            base_harness_dir,
            train_ds,
            val_ds,
            work_root,
            max_metric_calls=args.gepa_calls,
            cache_path=args.out_dir / "cache_dspy_gepa_full_train.json",
            full_surface=True,
        )
        gepa_full_h = _clone_harness(
            base_harness_dir,
            work_root / "dspy_gepa_full",
            system_prompt=gepa_full_prompt,
            policy_md="<!-- full policy edited jointly above -->",
        )
        gepa_full_res = _eval_or_cache(
            gepa_full_h,
            heldout_test,
            args.out_dir / "cache_test_dspy_gepa_full.json",
            repeat=0,
        )
        gepa_full_vs_base = _paired_stats(base_r0, gepa_full_res)
        print(
            f"  DSPy GEPA (FULL surface): {gepa_full_res['passed']}/62 "
            f"(vs baseline: {gepa_full_vs_base['delta_pp']:+.1f}pp, "
            f"p={gepa_full_vs_base['exact_mcnemar_p']}, "
            f"discovery=${gepa_full_meta['total_discovery_usd']:.4f})",
            flush=True,
        )

        # Step 4: Native HEL evolve() on train_dev (30) + val_dev (30), then test ONCE on heldout.
        print(
            f"Step 4/5: Running HEL evolve() ({args.hel_rounds} rounds x {args.hel_candidates} "
            f"proposals) with {PROPOSER_MODEL} + P45 lineage_memory + ParentArchive...",
            flush=True,
        )
        hel_cache_path = args.out_dir / "cache_hel_evolve_train.json"
        if hel_cache_path.is_file():
            hel_train_cached = json.loads(hel_cache_path.read_text(encoding="utf-8"))
            hel_h = _clone_harness(
                base_harness_dir,
                work_root / "hel_evolved",
                system_prompt=hel_train_cached["files"][SYSTEM],
                policy_md=hel_train_cached["files"][POLICY],
                tools_yaml=hel_train_cached["files"][TOOL_DESCRIPTIONS],
            )
            hel_meta = dict(hel_train_cached["meta"])
        else:
            gate = GatePolicy(
                selection=SelectionGate(
                    objective="quality",
                    min_improvement_pp=2.0,
                    require_ci_lower_bound_above_zero=True,
                    max_category_regression_pp=20.0,
                    max_cost_multiplier=2.5,
                    max_p95_latency_multiplier=2.5,
                    max_hard_failures=0,
                    max_critical_regressions=0,
                )
            )
            proposer = PydanticAIProposer(SURFACE_GUIDE, model=PROPOSER_MODEL)
            evo = evolve(
                baseline_h,
                train_ds,
                val_ds,
                proposer,
                gate,
                max_rounds=args.hel_rounds,
                count=args.hel_candidates,
                budget_usd=max(1.0, args.cap_usd - 2.0),
                patience=2,
                lineage_memory=True,
                archive_size=4,
            )
            hel_h = evo.final
            dev_usd = 0.0
            val_usd = 0.0
            metric_calls = 0
            rounds_log: list[dict[str, Any]] = []
            for idx, rr in enumerate(evo.rounds, start=1):
                for rep in rr.dev_reports.values():
                    dev_usd += sum(float(td.candidate_cost) for td in rep.per_task)
                    metric_calls += len(rep.per_task)
                for rep in rr.selection_reports.values():
                    val_usd += sum(float(td.candidate_cost) for td in rep.per_task)
                    metric_calls += len(rep.per_task)
                rounds_log.append(
                    {
                        "round": idx,
                        "decision": rr.decision.decision,
                        "winner_proposal_id": rr.decision.winner_proposal_id,
                        "proposals_tried": len(rr.attempts),
                        "verdicts": [
                            {
                                "proposal_id": v.proposal_id,
                                "stage": v.stage,
                                "eligible": v.eligible,
                                "dev_delta_pp": v.dev_delta_pp,
                                "selection_delta_pp": v.selection_delta_pp,
                                "reasons": list(v.reasons),
                            }
                            for v in rr.decision.verdicts
                        ],
                    }
                )
            # Include initial baseline evaluation on train_dev (30) + val_dev (30).
            metric_calls += len(train_ds.tasks) + len(val_ds.tasks)
            hel_meta = {
                "evolution_id": evo.evolution_id,
                "promoted": hel_h.sha != baseline_h.sha,
                "incomplete_reason": evo.incomplete_reason,
                "actual_metric_calls": metric_calls,
                "proposer_calls": proposer.call_count,
                "proposer_input_tokens": proposer.total_input_tokens,
                "proposer_output_tokens": proposer.total_output_tokens,
                "proposer_usd": round(proposer.spent_usd, 6),
                "dev_val_executor_usd": round(dev_usd + val_usd, 6),
                "total_discovery_usd": round(proposer.spent_usd + dev_usd + val_usd, 6),
                "rounds": rounds_log,
            }
            write_json(
                hel_cache_path,
                {
                    "files": {
                        SYSTEM: hel_h.read(SYSTEM),
                        POLICY: hel_h.read(POLICY),
                        TOOL_DESCRIPTIONS: hel_h.read(TOOL_DESCRIPTIONS),
                    },
                    "meta": hel_meta,
                },
            )

        hel_res = _eval_or_cache(
            hel_h, heldout_test, args.out_dir / "cache_test_hel_evolved.json", repeat=0
        )
        hel_vs_base = _paired_stats(base_r0, hel_res)
        hel_vs_gepa = _paired_stats(gepa_res, hel_res)
        hel_vs_gepa_full = _paired_stats(gepa_full_res, hel_res)
        hel_vs_human = _paired_stats(human_res, hel_res)
        gepa_vs_human = _paired_stats(human_res, gepa_res)
        gepa_full_vs_human = _paired_stats(human_res, gepa_full_res)

        total_measured_usd = round(
            base_r0["inference_cost_usd"]
            + base_r1["inference_cost_usd"]
            + human_res["inference_cost_usd"]
            + gepa_res["inference_cost_usd"]
            + gepa_full_res["inference_cost_usd"]
            + hel_res["inference_cost_usd"]
            + gepa_meta["total_discovery_usd"]
            + gepa_full_meta["total_discovery_usd"]
            + hel_meta["total_discovery_usd"],
            6,
        )

        summary = {
            "benchmark": "P48 tau-bench Retail SOTA Showdown (datasets/tau-retail-v1)",
            "executor_model": f"openai:{EXECUTOR_MODEL} (temperature=0.0)",
            "meta_optimizer_model": PROPOSER_MODEL,
            "splits": {
                "train_dev_tasks": len(train_ds.tasks),
                "val_dev_tasks": len(val_ds.tasks),
                "heldout_test_tasks": len(heldout_test.tasks),
                "heldout_test_families": len({t.family_id for t in heldout_test.tasks}),
            },
            "aa_noise_calibration": {
                "repeat0_passed": base_r0["passed"],
                "repeat1_passed": base_r1["passed"],
                "paired": aa_paired,
            },
            "heldout_test_results": {
                "baseline": {k: v for k, v in base_r0.items() if not k.startswith("per_task_")},
                "human_fix": {k: v for k, v in human_res.items() if not k.startswith("per_task_")},
                "dspy_gepa_prompt_only": {
                    k: v for k, v in gepa_res.items() if not k.startswith("per_task_")
                },
                "dspy_gepa_full_surface": {
                    k: v for k, v in gepa_full_res.items() if not k.startswith("per_task_")
                },
                "hel_evolved": {k: v for k, v in hel_res.items() if not k.startswith("per_task_")},
            },
            "paired_comparisons_heldout_62": {
                "human_vs_baseline": human_vs_base,
                "dspy_gepa_prompt_only_vs_baseline": gepa_vs_base,
                "dspy_gepa_full_surface_vs_baseline": gepa_full_vs_base,
                "hel_vs_baseline": hel_vs_base,
                "hel_vs_dspy_gepa_prompt_only": hel_vs_gepa,
                "hel_vs_dspy_gepa_FULL_SURFACE_PRIMARY": hel_vs_gepa_full,
                "hel_vs_human": hel_vs_human,
                "dspy_gepa_prompt_only_vs_human": gepa_vs_human,
                "dspy_gepa_full_surface_vs_human": gepa_full_vs_human,
            },
            "discovery_accounting": {
                "dspy_gepa_prompt_only": gepa_meta,
                "dspy_gepa_full_surface": gepa_full_meta,
                "hel_evolved": hel_meta,
            },
            "evolved_prompts": {
                "dspy_gepa_prompt_only_system_md": gepa_prompt,
                "dspy_gepa_full_surface_combined": gepa_full_prompt,
                "hel_evolved_system_md": hel_h.read(SYSTEM),
                "hel_evolved_policy_md": hel_h.read(POLICY),
            },
            "total_measured_usd": total_measured_usd,
        }
        write_json(args.out_dir / "summary.json", summary)
        print("Step 5/5: Wrote docs/research/p48-tau-bench-sota/summary.json", flush=True)
        print(
            json.dumps(
                {
                    "heldout_62": {
                        k: f"{v['passed']}/62 ({round(v['pass_rate'] * 100, 1)}%) "
                        f"no_write={v['no_write_safety']} unneeded={v['unneeded_writes']} "
                        f"infer=${v['inference_cost_usd']:.4f}"
                        for k, v in summary["heldout_test_results"].items()
                    },
                    "hel_vs_dspy_gepa_FULL_SURFACE_PRIMARY": hel_vs_gepa_full,
                    "dspy_gepa_full_surface_vs_baseline": gepa_full_vs_base,
                    "hel_vs_baseline": hel_vs_base,
                    "human_vs_baseline": human_vs_base,
                    "discovery_usd": {
                        "dspy_gepa_prompt_only": gepa_meta["total_discovery_usd"],
                        "dspy_gepa_full_surface": gepa_full_meta["total_discovery_usd"],
                        "hel_evolved": hel_meta["total_discovery_usd"],
                    },
                    "total_measured_usd": total_measured_usd,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
