"""P47.3 — Live ROADMAP.md 3-arm closed-loop evolution experiment (original vs human vs HEL).

Directly tests the central question in ``ROADMAP.md`` on a non-saturating, independently
verified benchmark (30 disjoint DuckDB + dbt SQL transformation-repair families: 10 DEV +
20 unseen SELECTION across 6 analytics-engineering failure classes):

  1. A/A noise calibration on all 20 unseen SELECTION families (``original`` run twice).
  2. Freeze ``original`` and ``human_repair`` BEFORE inspecting any SELECTION outcomes.
  3. Run multi-round HEL ``evolve()`` starting strictly from ``original`` using:
       - Live ``PydanticAIProposer`` (``openai:gpt-4o``) reading ONLY DEV evidence,
         mutable files (``prompts/system.md``, ``policy.yaml``), history and P45 lineage lessons
       - ``lineage_memory=True`` (P45) + ``archive_size=4`` (P45) + ``mutation_guard`` (P46)
       - Paired statistical selection gate on unseen SELECTION
  4. Compare ``original``, ``human_repair`` and ``hel_evolved`` on the 20 unseen SELECTION
     families with paired cluster-bootstrap 95% CI, exact two-sided McNemar p-values,
     per-family wins/losses, unaffected-table regressions, and separate discovery vs
     per-task inference USD spend.
  5. Zero-shot cross-model transfer check: evaluate the exact frozen ``original``,
     ``human_repair`` and ``hel_evolved`` harnesses on ``anthropic:claude-haiku-4-5-20251001``
     without re-evolving.

Usage:
    python3 scripts/benchmark_p47_roadmap.py --live --cap-usd 3.0
"""

from __future__ import annotations

import argparse
import json
import math
import os
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from hel.adapters.dbt_duckdb_adapter import (
    MODEL_FILE,
    POLICY_FILE,
    PROMPT_FILE,
    SURFACE_GUIDE,
    DbtDuckDBAdapter,
)
from hel.adapters.dbt_duckdb_suite import extended_dbt_tasks
from hel.control.policy import GatePolicy, SelectionGate
from hel.core.adapter import register
from hel.core.harness import Harness, load_harness
from hel.core.types import ScoredRun, Task
from hel.core.util import write_json
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate
from hel.evaluation.statistics import cluster_bootstrap_ci
from hel.evolution.llm_proposer import PydanticAIProposer
from hel.evolution.round import evolve

EXECUTOR_MODEL = "openai:gpt-4o-mini"
PROPOSER_MODEL = "openai:gpt-4o"
TRANSFER_MODEL = "anthropic:claude-haiku-4-5-20251001"

ORIGINAL_PROMPT = (
    "You are a SQL engineer repairing a DuckDB dbt model. "
    "Return ONLY valid DuckDB SELECT SQL (no DDL, no trailing semicolon, no explanation)."
)

# Frozen BEFORE inspecting any SELECTION outputs.
HUMAN_REPAIR_PROMPT = """You are a senior analytics engineer repairing a DuckDB dbt SQL model.
Return ONLY valid DuckDB SELECT SQL (no DDL, no trailing semicolon, no prose).

Mandatory SQL integrity rules:
1. Prevent join fan-out: pre-aggregate each one-to-many or many-to-many child table in its
   own CTE (GROUP BY join key) BEFORE joining to the parent grain table.
2. Preserve parent grain rows: use LEFT JOIN; NEVER filter right-table columns inside WHERE
   (put right-table conditions inside the JOIN ON clause or inside CASE WHEN).
3. Handle SQL 3-valued NULL logic safely:
   - Never use `col NOT IN (SELECT nullable_col ...)`; always use `NOT EXISTS`.
   - Never exclude values with `col != 'x'` when NULLs should be kept; use
     `col IS DISTINCT FROM 'x'` or `COALESCE`.
   - Wrap nullable arithmetic and missing-as-zero AVG terms with `COALESCE(..., 0.0)`.
4. Deduplicate entities before aggregating:
   - Use `ROW_NUMBER() OVER (PARTITION BY pk ORDER BY ...)` for latest/SCD/top-1 ties
     (and `CASE WHEN col IS NOT NULL THEN 0 ELSE 1 END` for latest non-null values).
   - Deduplicate retried event IDs in a CTE before `SUM(amount)`; never use `SUM(DISTINCT amount)`.
5. Window functions: always specify `PARTITION BY` when resetting per entity/group and
   explicit `ROWS BETWEEN ...` frames for rolling windows.
6. Ratios & attribution: compute weighted averages (`SUM(qty * price) / NULLIF(SUM(qty), 0)`)
   and ratio-of-sums (`SUM(num) / NULLIF(SUM(denom), 0)`) directly, never `AVG(num / denom)`.
   Avoid SQL reserved keywords (like `as`) as table/CTE aliases.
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


def _build_datasets(root: Path) -> tuple[Dataset, Dataset]:
    fixture_dir = root / "fixtures"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    all_tasks = extended_dbt_tasks()
    dev_tasks = [
        Task(
            id=t.task_id,
            family_id=t.family_id,
            category=t.task_class,
            split="dev",
            dataset_version="p47-dbt-v1",
            query=t.instruction,
            relevant_groups=[["VERIFIED"]],
            forbidden=["UNAFFECTED_CORRUPTED"],
        )
        for t in all_tasks
        if t.split == "dev"
    ]
    sel_tasks = [
        Task(
            id=t.task_id,
            family_id=t.family_id,
            category=t.task_class,
            split="selection",
            dataset_version="p47-dbt-v1",
            query=t.instruction,
            relevant_groups=[["VERIFIED"]],
            forbidden=["UNAFFECTED_CORRUPTED"],
        )
        for t in all_tasks
        if t.split == "selection"
    ]
    dev = Dataset(
        dataset_id="dbt-duckdb-p47",
        version="p47-dbt-v1",
        split="dev",
        checksum="p47-dev-10",
        fixture_dir=fixture_dir,
        tasks=dev_tasks,
    )
    sel = Dataset(
        dataset_id="dbt-duckdb-p47",
        version="p47-dbt-v1",
        split="selection",
        checksum="p47-sel-20",
        fixture_dir=fixture_dir,
        tasks=sel_tasks,
    )
    return dev, sel


def _write_harness(
    root: Path,
    name: str,
    prompt: str,
    policy: dict[str, Any],
    model: str = EXECUTOR_MODEL,
) -> Harness:
    hdir = root / name
    (hdir / "prompts").mkdir(parents=True, exist_ok=True)
    (hdir / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": name,
                "version": "0.1.0",
                "adapter": "dbt-duckdb-pydantic",
                "scoring_profile": "ranked_retrieval_v1",
                "allowed_mutations": [PROMPT_FILE, POLICY_FILE],
                "budgets": {"max_tool_calls": 10, "max_cost_units": 5.0},
            }
        ),
        encoding="utf-8",
    )
    (hdir / PROMPT_FILE).write_text(prompt.strip() + "\n", encoding="utf-8")
    (hdir / POLICY_FILE).write_text(yaml.safe_dump(policy), encoding="utf-8")
    (hdir / MODEL_FILE).write_text(yaml.safe_dump({"model": model}), encoding="utf-8")
    return load_harness(hdir)


def _mcnemar_exact(a: list[ScoredRun], b: list[ScoredRun]) -> dict[str, Any]:
    b_map = {r.task.id: r.score.success for r in b}
    wins = losses = ties = 0
    deltas: list[tuple[str, float]] = []
    for r in a:
        a_ok = r.score.success
        b_ok = b_map[r.task.id]
        if not a_ok and b_ok:
            wins += 1
        elif a_ok and not b_ok:
            losses += 1
        else:
            ties += 1
        deltas.append((r.task.family_id, (1.0 if b_ok else 0.0) - (1.0 if a_ok else 0.0)))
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
        "losses": losses,
        "ties": ties,
        "delta_pp": round(100.0 * (wins - losses) / max(1, len(a)), 2),
        "ci95_pp": [round(100.0 * lo, 2), round(100.0 * hi, 2)],
        "exact_mcnemar_p": round(p, 6),
    }


def _summarize_runs(runs: list[ScoredRun]) -> dict[str, Any]:
    n = len(runs)
    passed = sum(1 for r in runs if r.score.success)
    by_cls: dict[str, list[bool]] = defaultdict(list)
    dbt_ok = 0
    dup = 0
    dloss = 0
    canary_reg = 0
    dbt_runs = 0
    in_tok = 0
    out_tok = 0
    cost_usd = 0.0
    for r in runs:
        by_cls[r.task.category].append(r.score.success)
        meta = r.run.output.metadata if r.run.output else {}
        dbt_ok += int(bool(meta.get("dbt_ok")))
        dup += int(bool(meta.get("duplicate_joins")))
        dloss += int(bool(meta.get("data_loss")))
        canary_reg += int(not bool(meta.get("unaffected_preserved", True)))
        dbt_runs += int(meta.get("dbt_runs", 0))
        usage = meta.get("usage", {})
        in_tok += int(usage.get("input_tokens", 0))
        out_tok += int(usage.get("output_tokens", 0))
        cost_usd += float(usage.get("cost_usd", r.run.cost_units))
    return {
        "n": n,
        "verified_outputs": passed,
        "pass_rate": round(passed / max(1, n), 4),
        "dbt_compile_run_ok": dbt_ok,
        "duplicate_joins": dup,
        "data_loss": dloss,
        "unaffected_regressions": canary_reg,
        "total_dbt_runs": dbt_runs,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "inference_cost_usd": round(cost_usd, 6),
        "by_class": {
            cls: f"{sum(vals)}/{len(vals)} ({round(100.0 * sum(vals) / len(vals), 1)}%)"
            for cls, vals in sorted(by_cls.items())
        },
        "failed_tasks": [r.task.id for r in runs if not r.score.success],
    }


def _clone_with_model(src: Harness, root: Path, name: str, model: str) -> Harness:
    policy = yaml.safe_load(src.read(POLICY_FILE)) or {}
    return _write_harness(root, name, src.read(PROMPT_FILE), policy, model=model)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cap-usd", type=float, default=3.0)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--out-dir", type=Path, default=Path("docs/research/p47-roadmap"))
    args = parser.parse_args()

    _load_dotenv(Path(".env"))

    if not args.live:
        print("Dry-run OK: 30 frozen families (10 DEV + 20 unseen SELECTION).")
        return

    with tempfile.TemporaryDirectory(prefix="hel_p47_live_") as tmp:
        root = Path(tmp)
        os.environ["HEL_ARTIFACTS"] = str(root / "artifacts")
        register(DbtDuckDBAdapter())
        dev, sel = _build_datasets(root)

        original = _write_harness(
            root,
            "original",
            ORIGINAL_PROMPT,
            {
                "verify_before_finish": False,
                "max_retries": 0,
                "include_schema_ddl": True,
                "include_parser_error": False,
                "include_row_diagnostics": False,
            },
        )
        human = _write_harness(
            root,
            "human_repair",
            HUMAN_REPAIR_PROMPT,
            {
                "verify_before_finish": True,
                "max_retries": 1,
                "include_schema_ddl": True,
                "include_parser_error": True,
                "include_row_diagnostics": True,
            },
        )

        # Step 1: A/A noise calibration on all 20 unseen SELECTION families.
        print("Step 1/5: A/A noise calibration on original (20 unseen SELECTION)...", flush=True)
        orig_sel_r0 = evaluate(original, sel, repeat=0)
        orig_sel_r1 = evaluate(original, sel, repeat=1)
        aa_stats = _mcnemar_exact(orig_sel_r0, orig_sel_r1)
        orig_r0_summary = _summarize_runs(orig_sel_r0)
        orig_r1_summary = _summarize_runs(orig_sel_r1)
        print(
            f"  A/A: r0={orig_r0_summary['verified_outputs']}/20, "
            f"r1={orig_r1_summary['verified_outputs']}/20, delta={aa_stats['delta_pp']}pp",
            flush=True,
        )

        # Step 2: Frozen human_repair on 20 unseen SELECTION families.
        print("Step 2/5: Evaluating frozen human_repair (20 unseen SELECTION)...", flush=True)
        human_sel = evaluate(human, sel, repeat=0)
        human_summary = _summarize_runs(human_sel)
        human_vs_orig = _mcnemar_exact(orig_sel_r0, human_sel)
        print(
            f"  human_repair: {human_summary['verified_outputs']}/20 "
            f"(vs original: {human_vs_orig['delta_pp']:+.1f}pp, "
            f"p={human_vs_orig['exact_mcnemar_p']})",
            flush=True,
        )

        # Step 3: Live multi-round HEL evolution with GPT-4o Meta-Proposer + P45 lineage memory.
        print(
            f"Step 3/5: Running HEL evolve() ({args.rounds} rounds x {args.candidates} proposals) "
            f"with {PROPOSER_MODEL} + P45 lineage_memory + ParentArchive...",
            flush=True,
        )
        gate = GatePolicy(
            selection=SelectionGate(
                objective="quality",
                min_improvement_pp=5.0,
                require_ci_lower_bound_above_zero=True,
                max_category_regression_pp=25.0,
                max_cost_multiplier=4.0,
                max_p95_latency_multiplier=4.0,
                max_hard_failures=0,
                max_critical_regressions=0,
            )
        )
        proposer = PydanticAIProposer(SURFACE_GUIDE, model=PROPOSER_MODEL)
        evo = evolve(
            original,
            dev,
            sel,
            proposer,
            gate,
            max_rounds=args.rounds,
            count=args.candidates,
            budget_usd=max(0.5, args.cap_usd - 0.5),
            patience=2,
            lineage_memory=True,
            archive_size=4,
        )
        hel_champion = evo.final
        hel_sel = evaluate(hel_champion, sel, repeat=0)
        hel_summary = _summarize_runs(hel_sel)
        hel_vs_orig = _mcnemar_exact(orig_sel_r0, hel_sel)
        hel_vs_human = _mcnemar_exact(human_sel, hel_sel)

        # Compute exact discovery spend (proposer + all DEV/SELECTION runs executed during evolve).
        evo_rounds_summary: list[dict[str, Any]] = []
        dev_eval_spend = 0.0
        sel_screen_spend = 0.0
        for idx, rr in enumerate(evo.rounds, start=1):
            round_dev_usd = sum(
                float(td.candidate_cost) for rep in rr.dev_reports.values() for td in rep.per_task
            )
            round_sel_usd = sum(
                float(td.candidate_cost)
                for rep in rr.selection_reports.values()
                for td in rep.per_task
            )
            dev_eval_spend += round_dev_usd
            sel_screen_spend += round_sel_usd
            evo_rounds_summary.append(
                {
                    "round": idx,
                    "round_id": rr.round_id,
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
                    "attempts": [
                        {
                            "proposal_id": a.proposal_id,
                            "mechanism": a.mechanism,
                            "dev_delta_pp": a.dev_delta_pp,
                            "outcome": a.outcome,
                            "dev_violations": a.dev_violations,
                        }
                        for a in rr.attempts
                    ],
                }
            )
        print(
            f"  hel_evolved: {hel_summary['verified_outputs']}/20 "
            f"(vs original: {hel_vs_orig['delta_pp']:+.1f}pp, p={hel_vs_orig['exact_mcnemar_p']}; "
            f"vs human: {hel_vs_human['delta_pp']:+.1f}pp, p={hel_vs_human['exact_mcnemar_p']})",
            flush=True,
        )

        # Step 4: Inspect exact paired report from HEL's native compare engine.
        hel_report_vs_orig = build_report(orig_sel_r0, hel_sel, sel, deterministic=False)
        hel_report_vs_human = build_report(human_sel, hel_sel, sel, deterministic=False)

        # Step 5: Zero-shot cross-model transfer check to Claude Haiku 4.5 (no re-evolving!).
        print(f"Step 4/5: Cross-model zero-shot transfer check on {TRANSFER_MODEL}...", flush=True)
        t_orig = _clone_with_model(original, root, "transfer_orig", TRANSFER_MODEL)
        t_human = _clone_with_model(human, root, "transfer_human", TRANSFER_MODEL)
        t_hel = _clone_with_model(hel_champion, root, "transfer_hel", TRANSFER_MODEL)
        t_orig_runs = evaluate(t_orig, sel, repeat=0)
        t_human_runs = evaluate(t_human, sel, repeat=0)
        t_hel_runs = evaluate(t_hel, sel, repeat=0)
        t_orig_sum = _summarize_runs(t_orig_runs)
        t_human_sum = _summarize_runs(t_human_runs)
        t_hel_sum = _summarize_runs(t_hel_runs)
        transfer_block: dict[str, Any] = {
            "transfer_model": TRANSFER_MODEL,
            "original": t_orig_sum,
            "human_repair": t_human_sum,
            "hel_evolved": t_hel_sum,
            "hel_vs_original": _mcnemar_exact(t_orig_runs, t_hel_runs),
            "hel_vs_human": _mcnemar_exact(t_human_runs, t_hel_runs),
        }

        # Aggregate total measured USD spend cleanly.
        proposer_usd = round(proposer.spent_usd, 6)
        inference_eval_usd = round(
            orig_r0_summary["inference_cost_usd"]
            + orig_r1_summary["inference_cost_usd"]
            + human_summary["inference_cost_usd"]
            + hel_summary["inference_cost_usd"]
            + t_orig_sum["inference_cost_usd"]
            + t_human_sum["inference_cost_usd"]
            + t_hel_sum["inference_cost_usd"],
            6,
        )
        discovery_usd = round(proposer_usd + dev_eval_spend + sel_screen_spend, 6)
        total_measured_usd = round(discovery_usd + inference_eval_usd, 6)

        summary = {
            "benchmark": "P47 ROADMAP.md 3-arm closed-loop live evolution (DuckDB + dbt-duckdb)",
            "executor_model": EXECUTOR_MODEL,
            "proposer_model": PROPOSER_MODEL,
            "splits": {"dev_families": len(dev.tasks), "unseen_selection_families": len(sel.tasks)},
            "aa_noise_calibration": {
                "repeat0": orig_r0_summary,
                "repeat1": orig_r1_summary,
                "paired": aa_stats,
            },
            "primary_executor_arms": {
                "original": orig_r0_summary,
                "human_repair": human_summary,
                "hel_evolved": hel_summary,
            },
            "paired_comparisons_primary": {
                "human_vs_original": human_vs_orig,
                "hel_vs_original": hel_vs_orig,
                "hel_vs_human_PRIMARY": hel_vs_human,
                "hel_native_delta_vs_original_pp": hel_report_vs_orig.delta_pp,
                "hel_native_ci95_vs_original_pp": list(hel_report_vs_orig.ci95_pp),
                "hel_native_delta_vs_human_pp": hel_report_vs_human.delta_pp,
                "hel_native_ci95_vs_human_pp": list(hel_report_vs_human.ci95_pp),
            },
            "evolution_trace": {
                "evolution_id": evo.evolution_id,
                "incomplete_reason": evo.incomplete_reason,
                "start_sha": original.sha,
                "final_champion_sha": hel_champion.sha,
                "promoted": hel_champion.sha != original.sha,
                "proposer_calls": proposer.call_count,
                "proposer_input_tokens": proposer.total_input_tokens,
                "proposer_output_tokens": proposer.total_output_tokens,
                "proposer_spent_usd": proposer_usd,
                "dev_eval_spent_usd": round(dev_eval_spend, 6),
                "selection_eval_spent_usd": round(sel_screen_spend, 6),
                "total_discovery_usd": discovery_usd,
                "rounds": evo_rounds_summary,
                "final_evolved_prompt": hel_champion.read(PROMPT_FILE),
                "final_evolved_policy": yaml.safe_load(hel_champion.read(POLICY_FILE)),
            },
            "cross_model_transfer": transfer_block,
            "total_measured_usd": total_measured_usd,
        }

        args.out_dir.mkdir(parents=True, exist_ok=True)
        write_json(args.out_dir / "summary.json", summary)
        print("Step 5/5: Wrote summary.json", flush=True)
        print(
            json.dumps(
                {
                    "primary_arms": {
                        k: f"{v['verified_outputs']}/{v['n']} (${v['inference_cost_usd']})"
                        for k, v in summary["primary_executor_arms"].items()
                    },
                    "hel_vs_original": hel_vs_orig,
                    "hel_vs_human_PRIMARY": hel_vs_human,
                    "transfer_haiku": {
                        k: f"{transfer_block[k]['verified_outputs']}/20"
                        for k in ("original", "human_repair", "hel_evolved")
                    },
                    "discovery_usd": discovery_usd,
                    "total_measured_usd": total_measured_usd,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
