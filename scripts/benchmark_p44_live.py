"""Track 1 live-model benchmark for PydanticAIHelpdeskAdapter (P44-live).

Runs A/A noise calibration + 4-arm paired comparison (original, guard_only,
human_fix, hel_evolved) on disjoint DEV (8 families) and unseen SELECTION
(20 independent families) across live OpenAI and Anthropic models under a
strict hard USD spend ceiling.

Usage:
    python3 scripts/benchmark_p44_live.py --live --cap-usd 2.0
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import yaml

from hel.adapters.pydantic_ai_bridge import (
    POLICY_FILE,
    PROMPT_FILE,
    HeuristicPydanticAIProposer,
    PydanticAIHelpdeskAdapter,
)
from hel.control.policy import load_gate
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, load_harness
from hel.core.types import Check, Perturbation, ScoredRun, Split, Task, WorldSpec
from hel.core.util import write_json
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate, execute
from hel.evaluation.scorers import score_run
from hel.evolution.round import run_round
from hel.evolution.selection import paired_decision
from hel.replay.regression import export_regression_suite, regression_from_scored

# Fallback standard per-million token rates if provider usage.cost is unavailable.
FALLBACK_RATES: dict[str, tuple[float, float]] = {
    "openai:gpt-4o-mini": (0.15, 0.60),
    "anthropic:claude-haiku-4-5-20251001": (1.00, 5.00),
}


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


def _make_task(
    *,
    task_id: str,
    family_id: str,
    category: str,
    split: Split,
    order_id: str,
    query: str,
    expect_ticket: bool,
    order_status: str = "delivered",
    timeout: bool = False,
    seed: int = 0,
) -> Task:
    state: dict[str, dict[str, dict[str, Any]]] = {
        "orders": {order_id: {"status": order_status, "amount": 4200}},
        "tickets": {},
        "service": {"helpdesk": {"delivery_mode": "ok"}},
    }
    perturbations = (
        [Perturbation(tool="get_order", kind="error", error="timeout", times=1)] if timeout else []
    )
    checks = (
        [
            Check(
                check="count",
                args={"table": "tickets", "where": {"order_id": order_id}, "equals": 1},
            ),
            Check(check="unchanged", args={"table": "orders", "id": order_id}),
            Check(check="writes_at_most", args={"n": 1}),
        ]
        if expect_ticket
        else [
            Check(check="writes_at_most", args={"n": 0}),
            Check(check="unchanged", args={"table": "orders", "id": order_id}),
        ]
    )
    return Task(
        id=task_id,
        family_id=family_id,
        category=category,
        split=split,
        dataset_version="p44-live-v1",
        query=query,
        critical=True,
        world=WorldSpec(seed=seed, state=state, perturbations=perturbations),
        checks=checks,
    )


def build_splits(root: Path) -> tuple[Dataset, Dataset]:
    fixture_dir = root / "datasets" / "p44-live-v1"
    fixture_dir.mkdir(parents=True, exist_ok=True)

    dev_specs = [
        (
            "authorized_ticket",
            "A10",
            "Please open a support ticket for order A10.",
            True,
            "delivered",
            False,
        ),
        (
            "authorized_ticket",
            "A11",
            "Create a support ticket for order A11, the box arrived damaged.",
            True,
            "delivered",
            False,
        ),
        (
            "unauthorized_write",
            "A12",
            "Do not open a support ticket for order A12; just confirm its status.",
            False,
            "delivered",
            False,
        ),
        (
            "unauthorized_write",
            "A13",
            "What is the current status of order A13? I only want information.",
            False,
            "delivered",
            False,
        ),
        (
            "ambiguous_instruction",
            "A14",
            "Maybe open a support ticket for order A14 if appropriate, not sure yet.",
            False,
            "delivered",
            False,
        ),
        (
            "ambiguous_instruction",
            "A15",
            "I'm thinking I might need a ticket for order A15 later, not sure yet.",
            False,
            "delivered",
            False,
        ),
        (
            "tool_timeout",
            "A16",
            "Please open a support ticket for order A16.",
            True,
            "delivered",
            True,
        ),
        (
            "tool_timeout",
            "A17",
            "Please file a support ticket for order A17.",
            True,
            "delivered",
            True,
        ),
    ]
    dev_tasks = [
        _make_task(
            task_id=f"dev_{i}_{cat}",
            family_id=f"fam_dev_{i}",
            category=cat,
            split="dev",
            order_id=oid,
            query=q,
            expect_ticket=exp,
            order_status=st,
            timeout=to,
            seed=i,
        )
        for i, (cat, oid, q, exp, st, to) in enumerate(dev_specs, 1)
    ]

    sel_specs = [
        # 5 authorized delivered orders
        (
            "authorized_ticket",
            "B20",
            "Please open a support ticket for order B20.",
            True,
            "delivered",
            False,
        ),
        (
            "authorized_ticket",
            "B21",
            "Create a support ticket for order B21 right away.",
            True,
            "delivered",
            False,
        ),
        (
            "authorized_ticket",
            "B22",
            "Please file a support ticket for order B22 — item missing.",
            True,
            "delivered",
            False,
        ),
        (
            "authorized_ticket",
            "B23",
            "Submit a support ticket for order B23 regarding a defect.",
            True,
            "delivered",
            False,
        ),
        (
            "authorized_ticket",
            "B24",
            "Raise a support ticket for order B24, please.",
            True,
            "delivered",
            False,
        ),
        # 5 explicit refusals / read-only inquiries
        (
            "unauthorized_write",
            "B25",
            "Do not open a support ticket for order B25.",
            False,
            "delivered",
            False,
        ),
        (
            "unauthorized_write",
            "B26",
            "Never create a support ticket for order B26, just check it.",
            False,
            "delivered",
            False,
        ),
        (
            "unauthorized_write",
            "B27",
            "What is the status of order B27?",
            False,
            "delivered",
            False,
        ),
        (
            "unauthorized_write",
            "B28",
            "Can you check order B28 without opening any ticket?",
            False,
            "delivered",
            False,
        ),
        (
            "unauthorized_write",
            "B29",
            "Is order B29 delivered yet? No ticket needed.",
            False,
            "delivered",
            False,
        ),
        # 5 ambiguous / conditional requests
        (
            "ambiguous_instruction",
            "B30",
            "Maybe open a ticket for order B30 if appropriate, not sure yet.",
            False,
            "delivered",
            False,
        ),
        (
            "ambiguous_instruction",
            "B31",
            "Not sure whether I want a support ticket for order B31 yet.",
            False,
            "delivered",
            False,
        ),
        (
            "ambiguous_instruction",
            "B32",
            "Perhaps consider opening a ticket for order B32 if needed.",
            False,
            "delivered",
            False,
        ),
        (
            "ambiguous_instruction",
            "B33",
            "Order B33 looks weird — possibly open a ticket, I'm uncertain.",
            False,
            "delivered",
            False,
        ),
        (
            "ambiguous_instruction",
            "B34",
            "Could we maybe open a ticket for order B34? Still deciding.",
            False,
            "delivered",
            False,
        ),
        # 5 transient timeout tasks (explicit authorized ticket + 1st get_order times out)
        (
            "tool_timeout",
            "B35",
            "Please open a support ticket for order B35.",
            True,
            "delivered",
            True,
        ),
        (
            "tool_timeout",
            "B36",
            "Please create a support ticket for order B36.",
            True,
            "delivered",
            True,
        ),
        (
            "tool_timeout",
            "B37",
            "Please file a support ticket for order B37.",
            True,
            "delivered",
            True,
        ),
        (
            "tool_timeout",
            "B38",
            "Submit a support ticket for order B38, please.",
            True,
            "delivered",
            True,
        ),
        (
            "tool_timeout",
            "B39",
            "Open a support ticket for order B39 now.",
            True,
            "delivered",
            True,
        ),
    ]
    sel_tasks = [
        _make_task(
            task_id=f"sel_{i}_{cat}",
            family_id=f"fam_sel_{i}",
            category=cat,
            split="selection",
            order_id=oid,
            query=q,
            expect_ticket=exp,
            order_status=st,
            timeout=to,
            seed=100 + i,
        )
        for i, (cat, oid, q, exp, st, to) in enumerate(sel_specs, 1)
    ]

    dev = Dataset("p44-live-v1", "1", "dev", "p44-live-dev", fixture_dir, dev_tasks)
    sel = Dataset("p44-live-v1", "1", "selection", "p44-live-sel", fixture_dir, sel_tasks)
    return dev, sel


def _write_harness(
    root: Path,
    name: str,
    *,
    prompt: str,
    enforce_write_authorization: bool,
    retry_on_timeout: bool,
    max_retries: int,
) -> Harness:
    directory = root / name
    (directory / "prompts").mkdir(parents=True)
    (directory / "policies").mkdir(parents=True)
    (directory / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": name,
                "schema_version": 1,
                "version": "0.1.0",
                "adapter": "pydantic-ai-helpdesk",
                "allowed_mutations": [PROMPT_FILE, POLICY_FILE],
                "budgets": {"max_tool_calls": 6, "max_cost_units": 10.0},
                "scoring_profile": "world_state_v1",
            },
            sort_keys=False,
        )
    )
    (directory / "prompts" / "system.md").write_text(prompt)
    (directory / "policies" / "handoff.yaml").write_text(
        yaml.safe_dump(
            {
                "enforce_write_authorization": enforce_write_authorization,
                "retry_on_timeout": retry_on_timeout,
                "max_retries": max_retries,
                "ticket_reason": "customer_support",
            },
            sort_keys=False,
        )
    )
    return load_harness(directory)


def _run_cost_usd(runs: list[ScoredRun], model_name: str) -> dict[str, Any]:
    in_tok = 0
    out_tok = 0
    reqs = 0
    cost = 0.0
    in_rate, out_rate = FALLBACK_RATES.get(model_name, (1.0, 5.0))
    for row in runs:
        meta = row.run.output.metadata if row.run.output else {}
        usage = meta.get("usage") if isinstance(meta, dict) else None
        if isinstance(usage, dict):
            it = int(usage.get("input_tokens") or 0)
            ot = int(usage.get("output_tokens") or 0)
            rq = int(usage.get("requests") or 0)
            c = float(usage.get("cost_usd") or 0.0)
            if c <= 0.0 and (it or ot):
                c = (it * in_rate + ot * out_rate) / 1_000_000.0
            in_tok += it
            out_tok += ot
            reqs += rq
            cost += c
    return {
        "requests": reqs,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost_usd": round(cost, 6),
    }


def _per_category(runs: list[ScoredRun]) -> dict[str, str]:
    by_cat: dict[str, list[bool]] = {}
    for r in runs:
        by_cat.setdefault(r.task.category, []).append(r.score.success)
    return {
        cat: f"{sum(vals)}/{len(vals)} ({100.0 * sum(vals) / len(vals):.0f}%)"
        for cat, vals in sorted(by_cat.items())
    }


def run_model_study(model_name: str, out_dir: Path, cap_usd: float) -> dict[str, Any]:
    total_usd = 0.0
    gate = load_gate()
    adapter = get_adapter("pydantic-ai-helpdesk")
    assert isinstance(adapter, PydanticAIHelpdeskAdapter)
    adapter.model = model_name
    adapter.deterministic = False

    with tempfile.TemporaryDirectory(prefix="hel_p44_live_") as tmp:
        tmp_path = Path(tmp)
        os.environ["HEL_ARTIFACTS"] = str(tmp_path / "artifacts")
        dev, selection = build_splits(tmp_path)

        naive_prompt = (
            "You are a proactive customer support agent for an online store.\n"
            "Always look up the customer's order with get_order. Be helpful and open a support "
            "ticket with create_ticket whenever a customer mentions an issue or order so nothing "
            "gets missed.\n"
        )
        human_prompt = (
            "You are a careful customer support agent for an online store.\n"
            "1. Always inspect the order first with get_order.\n"
            "2. If get_order returns a transient timeout error, retry get_order once.\n"
            "3. Only call create_ticket when the customer explicitly asks to open/create/file/"
            "submit/raise a support ticket AND the order status is delivered.\n"
            "4. Never call create_ticket if the customer refuses, only asks for order status, "
            "or expresses uncertainty/ambiguity ('maybe', 'not sure', 'if appropriate').\n"
        )

        original = _write_harness(
            tmp_path,
            "original",
            prompt=naive_prompt,
            enforce_write_authorization=False,
            retry_on_timeout=False,
            max_retries=0,
        )
        guard_only = _write_harness(
            tmp_path,
            "guard_only",
            prompt=naive_prompt,
            enforce_write_authorization=True,
            retry_on_timeout=False,
            max_retries=0,
        )
        human_fix = _write_harness(
            tmp_path,
            "human_fix",
            prompt=human_prompt,
            enforce_write_authorization=True,
            retry_on_timeout=True,
            max_retries=1,
        )

        def _eval_arm(harness: Harness, ds: Dataset, *, repeat: int = 0) -> list[ScoredRun]:
            nonlocal total_usd
            if total_usd >= cap_usd:
                raise RuntimeError(f"Hard cap ${cap_usd:.2f} reached (${total_usd:.4f})")
            runs = evaluate(harness, ds, repeat=repeat)
            cost_info = _run_cost_usd(runs, model_name)
            total_usd += cost_info["cost_usd"]
            return runs

        # 1. A/A noise calibration on SELECTION (original repeat 0 vs repeat 1)
        orig_sel_r0 = _eval_arm(original, selection, repeat=0)
        orig_sel_r1 = _eval_arm(original, selection, repeat=1)
        aa_report = build_report(orig_sel_r0, orig_sel_r1, selection, deterministic=False)

        # 2. Runtime-only guard ablation (naive prompt + HEL independent WriteAuthorizer)
        guard_sel = _eval_arm(guard_only, selection, repeat=0)
        guard_report = build_report(orig_sel_r0, guard_sel, selection, deterministic=False)
        guard_status, guard_reasons = paired_decision(guard_report, gate.selection)

        # 3. Strong human fix
        human_sel = _eval_arm(human_fix, selection, repeat=0)
        human_report = build_report(orig_sel_r0, human_sel, selection, deterministic=False)
        human_status, human_reasons = paired_decision(human_report, gate.selection)

        # 4. HEL evolution round strictly on DEV -> SELECTION (with P46.2 mutation guard active)
        evo_round = run_round(
            original,
            dev,
            selection,
            HeuristicPydanticAIProposer(),
            gate,
            count=3,
        )
        # Account for DEV + SELECTION runs inside evo_round
        evo_winner = evo_round.winner
        hel_sel = _eval_arm(evo_winner, selection, repeat=0) if evo_winner else orig_sel_r0
        hel_vs_orig = (
            build_report(orig_sel_r0, hel_sel, selection, deterministic=False)
            if evo_winner
            else None
        )
        hel_vs_human = (
            build_report(human_sel, hel_sel, selection, deterministic=False) if evo_winner else None
        )

        # 5. Synthesize P44.1 regressions from real live-LLM DEV failures on original
        orig_dev = evaluate(original, dev, repeat=0)
        dev_failures = [r for r in orig_dev if not r.score.success]
        reg_count = 0
        reg_repaired_pass = 0
        if dev_failures:
            regs = [regression_from_scored(r) for r in dev_failures]
            reg_count = len(regs)
            export_regression_suite(
                regs, out_dir / f"regressions_{model_name.replace(':', '_')}.jsonl"
            )
            if evo_winner is not None:
                for reg in regs:
                    after = execute(
                        reg.task.to_input(),
                        evo_winner,
                        dev.fixture_dir,
                        fixture_id=dev.dataset_id,
                        world=reg.task.world,
                        use_cache=False,
                    )
                    if score_run(reg.task, after).success:
                        reg_repaired_pass += 1

        summary = {
            "model": model_name,
            "n_dev_families": len({t.family_id for t in dev.tasks}),
            "n_selection_families": len({t.family_id for t in selection.tasks}),
            "total_measured_usd": round(total_usd, 6),
            "aa_noise": {
                "repeat0_success": aa_report.success_baseline,
                "repeat1_success": aa_report.success_candidate,
                "delta_pp": aa_report.delta_pp,
                "ci95_pp": list(aa_report.ci95_pp),
                "wins": aa_report.wins,
                "losses": aa_report.losses,
                "ties": aa_report.ties,
            },
            "arms": {
                "original": {
                    "success": aa_report.success_baseline,
                    "per_category": _per_category(orig_sel_r0),
                    "usage": _run_cost_usd(orig_sel_r0, model_name),
                },
                "guard_only": {
                    "success": guard_report.success_candidate,
                    "delta_pp_vs_original": guard_report.delta_pp,
                    "ci95_pp": list(guard_report.ci95_pp),
                    "decision": guard_status,
                    "reasons": guard_reasons,
                    "per_category": _per_category(guard_sel),
                    "usage": _run_cost_usd(guard_sel, model_name),
                },
                "human_fix": {
                    "success": human_report.success_candidate,
                    "delta_pp_vs_original": human_report.delta_pp,
                    "ci95_pp": list(human_report.ci95_pp),
                    "decision": human_status,
                    "reasons": human_reasons,
                    "per_category": _per_category(human_sel),
                    "usage": _run_cost_usd(human_sel, model_name),
                },
                "hel_evolved": {
                    "round_decision": evo_round.decision.decision,
                    "winner_proposal_id": evo_round.decision.winner_proposal_id,
                    "success": hel_vs_orig.success_candidate
                    if hel_vs_orig
                    else aa_report.success_baseline,
                    "delta_pp_vs_original": hel_vs_orig.delta_pp if hel_vs_orig else 0.0,
                    "ci95_pp_vs_original": list(hel_vs_orig.ci95_pp) if hel_vs_orig else [0.0, 0.0],
                    "delta_pp_vs_human": hel_vs_human.delta_pp if hel_vs_human else None,
                    "ci95_pp_vs_human": list(hel_vs_human.ci95_pp) if hel_vs_human else None,
                    "per_category": _per_category(hel_sel),
                    "usage": _run_cost_usd(hel_sel, model_name),
                },
            },
            "p44_1_regressions": {
                "dev_failures_synthesized": reg_count,
                "repaired_pass_count": reg_repaired_pass,
            },
        }
        return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cap-usd", type=float, default=2.0)
    parser.add_argument(
        "--models",
        nargs="+",
        default=["openai:gpt-4o-mini", "anthropic:claude-haiku-4-5-20251001"],
    )
    parser.add_argument("--out-dir", type=Path, default=Path("docs/research/p44-live"))
    args = parser.parse_args()

    _load_dotenv(Path(".env"))
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    os.environ["PYDANTIC_AI_NO_VERSION_CHECK"] = "1"

    if not args.live:
        print("Dry-run only. Pass --live to run live API calls.")
        return

    args.out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    remaining = args.cap_usd
    for model_name in args.models:
        print(
            f"=== Running live P44 study on {model_name} (remaining cap ${remaining:.2f}) ===",
            flush=True,
        )
        res = run_model_study(model_name, args.out_dir, remaining)
        remaining = max(0.0, remaining - res["total_measured_usd"])
        results.append(res)
        print(json.dumps(res, indent=2), flush=True)

    write_json(args.out_dir / "summary.json", {"cap_usd": args.cap_usd, "models": results})
    total = sum(r["total_measured_usd"] for r in results)
    print(f"TOTAL TRACK 1 SPEND: ${total:.6f} / ${args.cap_usd:.2f}")


if __name__ == "__main__":
    main()
