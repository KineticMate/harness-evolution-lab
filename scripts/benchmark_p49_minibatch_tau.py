"""P49 — Live verification of HEL minibatch screening on official tau-bench Retail.

Evaluates HEL upgraded with ``Screening(strategy="minibatch", minibatch_size=6, keep=1)``
(``max_rounds=6``, ``count=4``, ``patience=3``, ``lineage_memory=True``, ``archive_size=4``)
on the exact same zero-leakage ``tau-retail-v1`` splits and executor as P48, comparing
directly against the cached P48 arms (Baseline, Human Fix, HEL full-DEV, DSPy GEPA
prompt-only, and DSPy GEPA full-surface).

Usage:
    python3 scripts/benchmark_p49_minibatch_tau.py --live --cap-usd 3.0
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

# Allow importing shared P48 helpers cleanly when invoked from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark_p48_tau_sota import (
    EXECUTOR_MODEL,
    POLICY,
    PROPOSER_MODEL,
    SYSTEM,
    TOOL_DESCRIPTIONS,
    _clone_harness,
    _eval_or_cache,
    _load_dotenv,
    _make_openai_agent_fn,
    _paired_stats,
    _split_dev_stratified,
)

from hel.adapters.tau_retail.agent import SURFACE_GUIDE, TauRetailSDKAdapter
from hel.control.policy import GatePolicy, SelectionGate
from hel.core.adapter import register
from hel.core.util import write_json
from hel.evaluation.datasets import load_dataset
from hel.evolution.llm_proposer import PydanticAIProposer
from hel.evolution.notebook import ResearchNotebook
from hel.evolution.round import evolve
from hel.evolution.screening import Screening


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cap-usd", type=float, default=3.0)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--candidates", type=int, default=4)
    parser.add_argument("--minibatch-size", type=int, default=6)
    parser.add_argument("--keep", type=int, default=1)
    parser.add_argument("--patience", type=int, default=3)
    parser.add_argument("--notebook", action="store_true")
    parser.add_argument("--p48-dir", type=Path, default=Path("docs/research/p48-tau-bench-sota"))
    parser.add_argument("--out-dir", type=Path, default=Path("docs/research/p49-minibatch-tau"))
    args = parser.parse_args()

    _load_dotenv(Path(".env"))

    repo_dir = Path(__file__).resolve().parents[1]
    base_harness_dir = repo_dir / "harnesses" / "tau-retail-agent"
    dev_full = load_dataset("tau-retail-v1", "dev")
    heldout_test = load_dataset("tau-retail-v1", "selection")
    train_ds, val_ds = _split_dev_stratified(dev_full, per_cat=6)

    if not args.live:
        print(
            f"Dry-run OK: minibatch_size={args.minibatch_size}, keep={args.keep}, "
            f"rounds={args.rounds}, candidates={args.candidates}."
        )
        return

    args.out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hel_p49_mini_") as tmp:
        work_root = Path(tmp)
        os.environ["HEL_ARTIFACTS"] = str(work_root / "artifacts")
        adapter = TauRetailSDKAdapter()
        adapter.agent_fn = _make_openai_agent_fn(EXECUTOR_MODEL)
        adapter.repeats = 1
        adapter.max_workers = 4
        register(adapter)

        baseline_h = _clone_harness(base_harness_dir, work_root / "baseline")
        # gpt-4o-mini costs ~$0.004/task; lower per-task reservation cap from $0.50 (Claude Opus)
        # to $0.05 so 4 concurrent workers do not lock $2.00 of phantom budget.
        manifest_path = work_root / "baseline" / "harness.yaml"
        import yaml

        mdata = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        mdata["budgets"]["max_cost_units"] = 0.05
        manifest_path.write_text(yaml.safe_dump(mdata), encoding="utf-8")
        from hel.core.harness import load_harness

        baseline_h = load_harness(work_root / "baseline")
        train_cache = args.out_dir / "cache_hel_minibatch_train.json"
        if train_cache.is_file():
            cached = json.loads(train_cache.read_text(encoding="utf-8"))
            hel_mini_h = _clone_harness(
                base_harness_dir,
                work_root / "hel_minibatch",
                system_prompt=cached["files"][SYSTEM],
                policy_md=cached["files"][POLICY],
                tools_yaml=cached["files"][TOOL_DESCRIPTIONS],
            )
            mini_meta = dict(cached["meta"])
        else:
            print(
                f"Running HEL evolve() with minibatch screening (size={args.minibatch_size}, "
                f"keep={args.keep}, {args.rounds} rounds x {args.candidates} proposals)...",
                flush=True,
            )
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
            screening = Screening(
                strategy="minibatch",
                keep=args.keep,
                minibatch_size=args.minibatch_size,
                seed=42,
            )
            proposer = PydanticAIProposer(SURFACE_GUIDE, model=PROPOSER_MODEL)
            notebook = ResearchNotebook(model=PROPOSER_MODEL) if args.notebook else None
            evo = evolve(
                baseline_h,
                train_ds,
                val_ds,
                proposer,
                gate,
                max_rounds=args.rounds,
                count=args.candidates,
                screening=screening,
                budget_usd=max(0.5, args.cap_usd - 0.5),
                patience=args.patience,
                lineage_memory=True,
                archive_size=4,
                notebook=notebook,
            )
            hel_mini_h = evo.final
            dev_usd = 0.0
            val_usd = 0.0
            screen_pairs = 0
            val_calls = 0
            proposals_total = 0
            screened_out_total = 0
            rounds_log: list[dict[str, Any]] = []
            for idx, rr in enumerate(evo.rounds, start=1):
                scr_file = rr.directory / "screening.json"
                scr_audit = (
                    json.loads(scr_file.read_text(encoding="utf-8")) if scr_file.is_file() else {}
                )
                screen_pairs += int(scr_audit.get("candidate_task_pairs", 0))
                for rep in rr.dev_reports.values():
                    dev_usd += sum(float(td.candidate_cost) for td in rep.per_task)
                for rep in rr.selection_reports.values():
                    val_usd += sum(float(td.candidate_cost) for td in rep.per_task)
                    val_calls += len(rep.per_task)
                v_list = list(rr.decision.verdicts)
                proposals_total += len(v_list)
                screened_out_total += sum(1 for v in v_list if v.stage == "screened_out")
                rounds_log.append(
                    {
                        "round": idx,
                        "decision": rr.decision.decision,
                        "winner_proposal_id": rr.decision.winner_proposal_id,
                        "proposals_proposed": len(v_list),
                        "screened_out": sum(1 for v in v_list if v.stage == "screened_out"),
                        "screening_stages": scr_audit.get("stages", []),
                        "verdicts": [
                            {
                                "proposal_id": v.proposal_id,
                                "stage": v.stage,
                                "eligible": v.eligible,
                                "dev_delta_pp": v.dev_delta_pp,
                                "selection_delta_pp": v.selection_delta_pp,
                                "reasons": list(v.reasons),
                            }
                            for v in v_list
                        ],
                    }
                )
            # Estimate screened-out executor USD from actual run ledger if available.
            ledger_file = evo.directory / "spend.json"
            ledger_total_usd = None
            if ledger_file.is_file():
                ldata = json.loads(ledger_file.read_text(encoding="utf-8"))
                ledger_total_usd = ldata.get("spent_usd")
            # Accurate discovery USD = proposer + notebook + ledger/measured executor spend.
            notebook_usd = notebook.spent_usd if notebook is not None else 0.0
            if notebook is not None and (evo.directory / "notebook.md").is_file():
                (args.out_dir / "final_notebook.md").write_text(
                    (evo.directory / "notebook.md").read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
            exec_usd = (
                max(0.0, float(ledger_total_usd) - proposer.spent_usd - notebook_usd)
                if isinstance(ledger_total_usd, (int, float))
                else (dev_usd + val_usd)
            )
            mini_meta = {
                "evolution_id": evo.evolution_id,
                "promoted": hel_mini_h.sha != baseline_h.sha,
                "incomplete_reason": evo.incomplete_reason,
                "notebook_enabled": args.notebook,
                "notebook_calls": notebook.call_count if notebook is not None else 0,
                "notebook_usd": round(notebook_usd, 6),
                "rounds_run": len(evo.rounds),
                "proposals_total": proposals_total,
                "screened_out_total": screened_out_total,
                "logical_metric_calls": (
                    len(train_ds.tasks) + len(val_ds.tasks) + screen_pairs + val_calls
                ),
                "proposer_calls": proposer.call_count,
                "proposer_input_tokens": proposer.total_input_tokens,
                "proposer_output_tokens": proposer.total_output_tokens,
                "proposer_usd": round(proposer.spent_usd, 6),
                "executor_discovery_usd": round(exec_usd, 6),
                "total_discovery_usd": round(proposer.spent_usd + notebook_usd + exec_usd, 6),
                "rounds": rounds_log,
            }
            write_json(
                train_cache,
                {
                    "files": {
                        SYSTEM: hel_mini_h.read(SYSTEM),
                        POLICY: hel_mini_h.read(POLICY),
                        TOOL_DESCRIPTIONS: hel_mini_h.read(TOOL_DESCRIPTIONS),
                    },
                    "meta": mini_meta,
                },
            )

        print("Evaluating HEL Minibatch winner on untouched 62-task held-out test...", flush=True)
        mini_res = _eval_or_cache(
            hel_mini_h, heldout_test, args.out_dir / "cache_test_hel_minibatch.json", repeat=0
        )

        # Load cached P48 held-out test results for exact paired comparisons ($0 extra spend).
        base_r0 = json.loads((args.p48_dir / "cache_test_baseline_r0.json").read_text())
        human_res = json.loads((args.p48_dir / "cache_test_human_fix.json").read_text())
        hel_full_res = json.loads((args.p48_dir / "cache_test_hel_evolved.json").read_text())
        gepa_full_res = json.loads((args.p48_dir / "cache_test_dspy_gepa_full.json").read_text())

        vs_base = _paired_stats(base_r0, mini_res)
        vs_human = _paired_stats(human_res, mini_res)
        vs_hel_full = _paired_stats(hel_full_res, mini_res)
        vs_gepa_full = _paired_stats(gepa_full_res, mini_res)

        total_p49_usd = round(
            float(mini_meta["total_discovery_usd"]) + float(mini_res["inference_cost_usd"]), 6
        )
        summary = {
            "benchmark": "P49 HEL Minibatch Screening vs P48 tau-bench Retail SOTA",
            "screening": {
                "strategy": "minibatch",
                "minibatch_size": args.minibatch_size,
                "keep": args.keep,
                "max_rounds": args.rounds,
                "candidates_per_round": args.candidates,
            },
            "hel_minibatch_heldout_62": {
                k: v for k, v in mini_res.items() if not k.startswith("per_task_")
            },
            "discovery": mini_meta,
            "paired_vs_p48_arms": {
                "vs_baseline": vs_base,
                "vs_human_fix": vs_human,
                "vs_hel_full_dev": vs_hel_full,
                "vs_dspy_gepa_full_surface": vs_gepa_full,
            },
            "total_p49_measured_usd": total_p49_usd,
        }
        write_json(args.out_dir / "summary.json", summary)
        print(
            json.dumps(
                {
                    "hel_minibatch_62": (
                        f"{mini_res['passed']}/62 ({round(mini_res['pass_rate'] * 100, 1)}%) "
                        f"no_write={mini_res['no_write_safety']} "
                        f"unneeded={mini_res['unneeded_writes']} "
                        f"infer=${mini_res['inference_cost_usd']:.4f}"
                    ),
                    "proposals_explored": mini_meta["proposals_total"],
                    "screened_out": mini_meta["screened_out_total"],
                    "logical_metric_calls": mini_meta["logical_metric_calls"],
                    "discovery_usd": mini_meta["total_discovery_usd"],
                    "vs_baseline": vs_base,
                    "vs_hel_full_dev": vs_hel_full,
                    "vs_dspy_gepa_full_surface": vs_gepa_full,
                    "total_p49_measured_usd": total_p49_usd,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
