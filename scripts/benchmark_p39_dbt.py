"""Track 3 benchmark: P39 — Live paired comparison on isolated DuckDB + dbt SQL repair.

Protocol (locked before inspecting unseen SELECTION outputs):
- 12 disjoint SQL/dbt transformation-repair families: 4 DEV + 8 unseen SELECTION.
- Evaluates two live models (`openai:gpt-4o-mini` and `anthropic:claude-haiku-4-5-20251001`)
  across two paired harnesses on the 8 unseen SELECTION families:
    * ``arm_naive_single_shot``: given task instruction, schema DDL and broken SQL;
      emits candidate SQL once without execution feedback.
    * ``arm_hel_verified_loop``: executes candidate SQL inside a disposable DuckDB + dbt
      sandbox (`run_dbt_candidate`) and receives ONLY non-leaking structural diagnostics
      (dbt compile/run status, primary-key duplicate_joins flag, missing-key data_loss
      flag, actual row count, unaffected-canary integrity — NEVER hidden reference SQL or
      expected outputs), with up to 1 structured repair retry if verification fails.
- Records EVERY run including failures, dbt query/run counts, duplicate joins, data loss,
  unaffected-table regressions, exact token/USD spend, and paired cluster-bootstrap CI.
- Explicitly bounded to DuckDB + dbt-duckdb (zero Snowflake or production claims).

Usage:
    python3 scripts/benchmark_p39_dbt.py --live --cap-usd 4.0
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

from hel.adapters.dbt_duckdb_runner import (
    DbtTask,
    VerificationOutcome,
    describe_raw_schema,
    frozen_tasks,
    run_dbt_candidate,
)
from hel.core.util import write_json
from hel.evaluation.statistics import cluster_bootstrap_ci

MODELS: tuple[str, ...] = (
    "openai:gpt-4o-mini",
    "anthropic:claude-haiku-4-5-20251001",
)
RATES: dict[str, tuple[float, float]] = {
    "openai:gpt-4o-mini": (0.15, 0.60),
    "anthropic:claude-haiku-4-5-20251001": (1.00, 5.00),
}

_SQL_FENCE_RE = re.compile(r"```(?:sql)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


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


def _extract_sql(raw: str) -> str:
    m = _SQL_FENCE_RE.search(raw)
    sql = m.group(1) if m else raw
    sql = sql.strip().rstrip(";")
    return sql


def _llm_sql_call(
    model_name: str,
    instructions: str,
    prompt: str,
) -> tuple[str, int, int, float]:
    from pydantic_ai import Agent

    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    os.environ["PYDANTIC_AI_NO_VERSION_CHECK"] = "1"

    agent: Agent[None, str] = Agent(model_name, instructions=instructions)
    res = agent.run_sync(prompt)
    usage = res.usage
    it = int(getattr(usage, "input_tokens", 0) or 0)
    ot = int(getattr(usage, "output_tokens", 0) or 0)
    cost = float(getattr(usage, "cost", 0.0) or 0.0)
    if cost <= 0.0 and (it or ot):
        in_r, out_r = RATES[model_name]
        cost = (it * in_r + ot * out_r) / 1_000_000.0
    return _extract_sql(str(res.output)), it, ot, round(cost, 6)


def _non_leaking_diagnostic(out: VerificationOutcome) -> str:
    """Format strictly non-leaking structural diagnostics (no reference SQL or expected values)."""
    parts = [
        f"dbt_ok={out.dbt_ok}",
        f"verified_output={out.verified_output}",
        f"duplicate_joins={out.duplicate_joins}",
        f"data_loss={out.data_loss}",
        f"unaffected_preserved={out.unaffected_preserved}",
        f"row_count_actual={out.row_count_actual}",
    ]
    if out.error:
        parts.append(f"dbt_error={out.error}")
    return "; ".join(parts)


def _run_model_benchmark(
    model_name: str,
    tasks: list[DbtTask],
    cap_usd: float,
    cache_path: Path,
) -> dict[str, Any]:
    if cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("model") == model_name and len(cached.get("tasks", [])) == len(tasks):
            return dict(cached)

    naive_instructions = (
        "You are a SQL engineer repairing a DuckDB dbt model. "
        "Return ONLY valid DuckDB SELECT SQL (no DDL, no trailing semicolon, no explanation)."
    )
    hel_instructions = (
        "You are a senior analytics engineer repairing a DuckDB dbt model under strict grain and "
        "data-integrity guarantees.\n"
        "Checklist before writing SQL:\n"
        "1. Pre-aggregate many-to-one / many-to-many child tables in CTEs BEFORE joining "
        "to prevent fan-out.\n"
        "2. Preserve all parent grain rows via LEFT JOIN; never put a right-table filter "
        "in WHERE.\n"
        "3. Wrap nullable arithmetic terms with COALESCE(..., 0.0) or CASE.\n"
        "4. Deduplicate entity history via ROW_NUMBER() OVER (PARTITION BY pk ORDER BY ...) "
        "or COUNT(DISTINCT ...).\n"
        "Return ONLY valid DuckDB SELECT SQL (no DDL, no trailing semicolon, no explanation)."
    )

    spent = 0.0
    per_task: list[dict[str, Any]] = []
    naive_deltas: list[tuple[str, float]] = []

    for task in tasks:
        schema = describe_raw_schema(task)
        base_prompt = (
            f"TASK: {task.instruction}\n"
            f"MODEL_NAME: {task.model_name}\n"
            f"PRIMARY_KEY: {task.primary_key}\n"
            f"RAW_TABLES:\n{schema}\n"
            f"BROKEN_SQL:\n```sql\n{task.broken_sql.strip()}\n```\n"
            "Return ONLY the repaired SELECT SQL."
        )

        # Arm A: Naive single-shot repair
        sql_a, it_a, ot_a, cost_a = _llm_sql_call(model_name, naive_instructions, base_prompt)
        spent += cost_a
        if spent > cap_usd:
            raise RuntimeError(f"P39 budget cap ${cap_usd:.2f} exceeded (${spent:.4f})")
        out_a = run_dbt_candidate(task, sql_a)

        # Arm B: HEL checklist + verified repair loop (at most 1 retry on structural failure)
        sql_b1, it_b, ot_b, cost_b = _llm_sql_call(model_name, hel_instructions, base_prompt)
        spent += cost_b
        if spent > cap_usd:
            raise RuntimeError(f"P39 budget cap ${cap_usd:.2f} exceeded (${spent:.4f})")
        out_b = run_dbt_candidate(task, sql_b1)
        dbt_runs_b = 1
        sql_b_final = sql_b1
        retried = False
        if not out_b.verified_output:
            retried = True
            retry_prompt = (
                f"{base_prompt}\n\n"
                f"YOUR_PREVIOUS_SQL:\n```sql\n{sql_b1}\n```\n"
                f"SANDBOX_VERIFICATION_DIAGNOSTIC: {_non_leaking_diagnostic(out_b)}\n"
                "Fix the root cause (fan-out join, NULL arithmetic, dropped LEFT JOIN rows, "
                "wrong column names, or grain deduplication) and return ONLY corrected SELECT SQL."
            )
            sql_b2, it_b2, ot_b2, cost_b2 = _llm_sql_call(
                model_name, hel_instructions, retry_prompt
            )
            it_b += it_b2
            ot_b += ot_b2
            cost_b = round(cost_b + cost_b2, 6)
            spent += cost_b2
            if spent > cap_usd:
                raise RuntimeError(f"P39 budget cap ${cap_usd:.2f} exceeded (${spent:.4f})")
            out_b = run_dbt_candidate(task, sql_b2)
            dbt_runs_b = 2
            sql_b_final = sql_b2

        naive_deltas.append(
            (
                task.family_id,
                (1.0 if out_b.verified_output else 0.0) - (1.0 if out_a.verified_output else 0.0),
            )
        )
        per_task.append(
            {
                "task_id": task.task_id,
                "family_id": task.family_id,
                "task_class": task.task_class,
                "naive": {
                    **out_a.as_dict(),
                    "dbt_runs": 1,
                    "input_tokens": it_a,
                    "output_tokens": ot_a,
                    "cost_usd": cost_a,
                    "candidate_sql": sql_a,
                },
                "hel_verified_loop": {
                    **out_b.as_dict(),
                    "dbt_runs": dbt_runs_b,
                    "retried": retried,
                    "input_tokens": it_b,
                    "output_tokens": ot_b,
                    "cost_usd": cost_b,
                    "candidate_sql": sql_b_final,
                },
            }
        )

    def _agg(arm_key: str) -> dict[str, Any]:
        items = [t[arm_key] for t in per_task]
        n = len(items)
        return {
            "tasks": n,
            "verified_outputs": sum(1 for x in items if x["verified_output"]),
            "pass_rate": round(sum(1 for x in items if x["verified_output"]) / max(1, n), 4),
            "dbt_compile_run_ok": sum(1 for x in items if x["dbt_ok"]),
            "duplicate_joins": sum(1 for x in items if x["duplicate_joins"]),
            "data_loss": sum(1 for x in items if x["data_loss"]),
            "unaffected_regressions": sum(1 for x in items if not x["unaffected_preserved"]),
            "total_dbt_runs": sum(int(x["dbt_runs"]) for x in items),
            "total_input_tokens": sum(int(x["input_tokens"]) for x in items),
            "total_output_tokens": sum(int(x["output_tokens"]) for x in items),
            "cost_usd": round(sum(float(x["cost_usd"]) for x in items), 6),
        }

    lo, hi = cluster_bootstrap_ci(naive_deltas)
    result = {
        "model": model_name,
        "arms": {
            "naive_single_shot": _agg("naive"),
            "hel_verified_loop": _agg("hel_verified_loop"),
        },
        "paired_delta_ci95_pp": [round(lo * 100.0, 2), round(hi * 100.0, 2)],
        "total_usd": round(spent, 6),
        "tasks": per_task,
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(cache_path, result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cap-usd", type=float, default=4.0)
    parser.add_argument("--out-dir", type=Path, default=Path("docs/research/p39-dbt-duckdb"))
    args = parser.parse_args()

    _load_dotenv(Path(".env"))

    tasks = list(frozen_tasks())
    sel_tasks = [t for t in tasks if t.split == "selection"]
    if not args.live:
        print(f"Dry-run OK: {len(tasks)} total tasks ({len(sel_tasks)} unseen selection)")
        return

    args.out_dir.mkdir(parents=True, exist_ok=True)
    rem = args.cap_usd
    models_out: dict[str, Any] = {}
    for model_name in MODELS:
        slug = model_name.replace(":", "_").replace("/", "_")
        print(f"Running P39 DuckDB+dbt benchmark on {model_name}...", flush=True)
        res = _run_model_benchmark(
            model_name,
            sel_tasks,
            rem,
            cache_path=args.out_dir / f"cache_{slug}.json",
        )
        rem -= float(res["total_usd"])
        models_out[model_name] = res

    total_usd = round(sum(float(m["total_usd"]) for m in models_out.values()), 6)
    summary = {
        "engine": (
            "duckdb+dbt-duckdb (local disposable workspace, sanitized env; no Snowflake claims)"
        ),
        "total_frozen_families": len(tasks),
        "dev_families": len(tasks) - len(sel_tasks),
        "unseen_selection_families": len(sel_tasks),
        "models": models_out,
        "total_measured_usd": total_usd,
    }
    write_json(args.out_dir / "summary.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "models"}, indent=2))
    for m_name, m_val in models_out.items():
        print(m_name, json.dumps({"arms": m_val["arms"], "ci95_pp": m_val["paired_delta_ci95_pp"]}))
    print(f"TOTAL TRACK 3 SPEND: ${total_usd:.6f} / ${args.cap_usd:.2f}")


if __name__ == "__main__":
    main()
