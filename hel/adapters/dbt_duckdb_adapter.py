"""Native HEL AgentAdapter for live/mockable PydanticAI SQL repair over DuckDB + dbt (P47.2).

Connects a PydanticAI agent to HEL's standard `run_round()` / `evolve()` loop with:
- Declarative editable harness surface:
    * ``prompts/system.md`` — SQL engineering system prompt
    * ``policy.yaml``       — sandbox execution & retry diagnostic policy
- Frozen executor model in ``model.yaml`` (not in ``allowed_mutations``).
- Independent verification outside the agent workspace via ``run_dbt_candidate``.
- Non-leaking structural diagnostics (never exposes reference SQL or expected outputs).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hel.adapters.dbt_duckdb_runner import (
    DbtTask,
    VerificationOutcome,
    describe_raw_schema,
    run_dbt_candidate,
)
from hel.adapters.dbt_duckdb_suite import extended_dbt_tasks
from hel.control.spend import reserve_model_call
from hel.core.adapter import service_call
from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.core.util import canonical_json, sha256_text, short_id
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.twin.world import World

PROMPT_FILE = "prompts/system.md"
POLICY_FILE = "policy.yaml"
MODEL_FILE = "model.yaml"

RATES: dict[str, tuple[float, float]] = {
    "openai:gpt-4o-mini": (0.15, 0.60),
    "openai:gpt-4o": (2.50, 10.00),
    "anthropic:claude-haiku-4-5-20251001": (1.00, 5.00),
}

_SQL_FENCE_RE = re.compile(r"```(?:sql)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)

SURFACE_GUIDE = """Editable files for dbt-duckdb-pydantic:
1. `prompts/system.md` (plain markdown instructions for the SQL repair model):
   - Must instruct the model to return ONLY valid DuckDB SELECT SQL (no DDL, no semicolon).
   - Add general analytics-engineering principles (pre-aggregate multi-child joins in CTEs,
     avoid `NOT IN (SELECT nullable)` via `NOT EXISTS`, handle NULLs with `IS DISTINCT FROM`
     and `COALESCE`, keep `LEFT JOIN` filters in `ON` or `CASE`, deduplicate by primary/event
     key before summing, specify `PARTITION BY` and `ROWS BETWEEN` on windows, compute
     weighted averages and ratio-of-sums directly, guard denominators with `NULLIF`).
   - Never memorize task names, table names or test literals.
2. `policy.yaml` (strict YAML schema):
   - `verify_before_finish`: boolean (run candidate SQL in disposable DuckDB+dbt sandbox)
   - `max_retries`: integer 0..2 (bounded repair retries after sandbox failure)
   - `include_schema_ddl`: boolean (include raw table DDL in prompt)
   - `include_parser_error`: boolean (expose clean DuckDB parser/binder error line on retry)
   - `include_row_diagnostics`: boolean (expose non-leaking duplicate_joins/data_loss/row_count)
"""


class DbtPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    verify_before_finish: bool = False
    max_retries: int = Field(0, ge=0, le=2)
    include_schema_ddl: bool = True
    include_parser_error: bool = False
    include_row_diagnostics: bool = False


class DbtModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = "openai:gpt-4o-mini"


def _extract_sql(raw: str) -> str:
    match = _SQL_FENCE_RE.search(raw)
    sql = match.group(1) if match else raw
    return sql.strip().rstrip(";")


def _non_leaking_diagnostic(out: VerificationOutcome, policy: DbtPolicy) -> str:
    """Format strictly non-leaking sandbox feedback (zero reference SQL or expected values)."""
    parts = [
        f"dbt_ok={out.dbt_ok}",
        f"verified_output={out.verified_output}",
        f"unaffected_preserved={out.unaffected_preserved}",
    ]
    if policy.include_row_diagnostics:
        parts.extend(
            [
                f"duplicate_joins={out.duplicate_joins}",
                f"data_loss={out.data_loss}",
                f"row_count_actual={out.row_count_actual}",
            ]
        )
    if policy.include_parser_error and out.error:
        parts.append(f"duckdb_error={out.error}")
    return "; ".join(parts)


class DbtDuckDBAdapter:
    """Native HEL adapter wrapping a PydanticAI SQL-repair agent over DuckDB + dbt."""

    agent_id = "dbt-duckdb-pydantic"
    stateful = False
    deterministic = False
    repeats = 1
    max_workers = 4

    def __init__(
        self,
        tasks: tuple[DbtTask, ...] | None = None,
        *,
        model_override: Any = None,
    ) -> None:
        self._tasks = tasks if tasks is not None else extended_dbt_tasks()
        self._by_id: dict[str, DbtTask] = {t.task_id: t for t in self._tasks}
        self._model_override = model_override

    def validate(self, harness: Harness) -> list[str]:
        errors: list[str] = []
        if PROMPT_FILE not in harness.files or not harness.read(PROMPT_FILE).strip():
            errors.append(f"{PROMPT_FILE} must be non-empty")
        if POLICY_FILE not in harness.files:
            errors.append(f"missing {POLICY_FILE}")
        else:
            try:
                raw = yaml.safe_load(harness.read(POLICY_FILE))
                if not isinstance(raw, dict):
                    errors.append(f"{POLICY_FILE} must be a YAML mapping")
                else:
                    DbtPolicy.model_validate(raw)
            except (yaml.YAMLError, ValidationError) as exc:
                errors.append(f"{POLICY_FILE}: {exc}")
        if MODEL_FILE in harness.files:
            try:
                raw_m = yaml.safe_load(harness.read(MODEL_FILE))
                if not isinstance(raw_m, dict):
                    errors.append(f"{MODEL_FILE} must be a YAML mapping")
                else:
                    DbtModelConfig.model_validate(raw_m)
            except (yaml.YAMLError, ValidationError) as exc:
                errors.append(f"{MODEL_FILE}: {exc}")
        return errors

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        def _verify_tool(args: dict[str, Any]) -> dict[str, Any]:
            dbt_task = self._by_id[str(args["task_id"])]
            out = run_dbt_candidate(dbt_task, str(args["sql"]))
            return {
                "output": out.as_dict(),
                "latency_ms": out.duration_ms,
                "cost_units": 0.0,
            }

        return {"dbt_verify": Tool("dbt_verify", _verify_tool)}

    def fixture_sha(self, fixture_dir: Path) -> str:
        payload = [
            {
                "id": t.task_id,
                "family": t.family_id,
                "model": t.model_name,
                "broken": t.broken_sql.strip(),
            }
            for t in self._tasks
        ]
        return sha256_text(canonical_json(payload))

    def _call_model(
        self,
        model: Any,
        model_label: str,
        instructions: str,
        prompt: str,
        gateway: ToolGateway,
        recorder: TraceRecorder,
    ) -> tuple[str, int, int, float]:
        from pydantic_ai import Agent
        from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded

        os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
        os.environ["PYDANTIC_AI_NO_VERSION_CHECK"] = "1"

        prices = dict(RATES)
        if not isinstance(model, str) and model_label not in prices:
            prices[model_label] = (0.0, 0.0)
        request = {
            "model": model_label,
            "max_tokens": 1200,
            "system": instructions,
            "messages": [{"role": "user", "content": prompt}],
        }
        with (
            recorder.span("model.call", input={"model": model_label}) as sp,
            reserve_model_call("agent.model", request, prices) as reservation,
        ):
            agent: Agent[None, str] = Agent(model, instructions=instructions)
            with service_call(UnexpectedModelBehavior, UsageLimitExceeded):
                res = agent.run_sync(prompt)
            usage = getattr(res, "usage", None)
            it = int(getattr(usage, "input_tokens", 0) or 0)
            ot = int(getattr(usage, "output_tokens", 0) or 0)
            cost = float(getattr(usage, "cost", 0.0) or 0.0)
            if cost <= 0.0 and (it or ot):
                rate = prices.get(model_label)
                if rate is not None:
                    cost = (it * rate[0] + ot * rate[1]) / 1e6
            if reservation is not None and cost > 0.0:
                reservation.commit(cost)
            gateway.cost_units += cost
            sql = _extract_sql(str(res.output))
            sp.output = {
                "usage": {"input_tokens": it, "output_tokens": ot, "cost_usd": round(cost, 6)},
                "sql_chars": len(sql),
            }
            return sql, it, ot, round(cost, 6)

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput:
        dbt_task = self._by_id[task.task_id]
        instructions = harness.read(PROMPT_FILE).strip()
        policy = DbtPolicy.model_validate(yaml.safe_load(harness.read(POLICY_FILE)) or {})
        model_cfg = (
            DbtModelConfig.model_validate(yaml.safe_load(harness.read(MODEL_FILE)) or {})
            if MODEL_FILE in harness.files
            else DbtModelConfig()
        )
        model = self._model_override if self._model_override is not None else model_cfg.model
        model_label = model if isinstance(model, str) else type(model).__name__

        schema_block = (
            f"RAW_TABLES:\n{describe_raw_schema(dbt_task)}\n" if policy.include_schema_ddl else ""
        )
        base_prompt = (
            f"TASK: {dbt_task.instruction}\n"
            f"MODEL_NAME: {dbt_task.model_name}\n"
            f"PRIMARY_KEY: {dbt_task.primary_key}\n"
            f"{schema_block}"
            f"BROKEN_SQL:\n```sql\n{dbt_task.broken_sql.strip()}\n```\n"
            "Return ONLY the repaired DuckDB SELECT SQL."
        )

        total_in = 0
        total_out = 0
        total_cost = 0.0
        dbt_runs = 0

        sql, it, ot, cost = self._call_model(
            model, model_label, instructions, base_prompt, gateway, recorder
        )
        total_in += it
        total_out += ot
        total_cost += cost

        raw_out = gateway.call("dbt_verify", {"task_id": dbt_task.task_id, "sql": sql})
        outcome = VerificationOutcome(
            task_id=dbt_task.task_id,
            dbt_ok=bool(raw_out["dbt_ok"]),
            verified_output=bool(raw_out["verified_output"]),
            duplicate_joins=bool(raw_out["duplicate_joins"]),
            data_loss=bool(raw_out["data_loss"]),
            unaffected_preserved=bool(raw_out["unaffected_preserved"]),
            row_count_actual=int(raw_out["row_count_actual"]),
            row_count_expected=int(raw_out["row_count_expected"]),
            duration_ms=float(raw_out["duration_ms"]),
            error=str(raw_out["error"]) if raw_out.get("error") else None,
        )
        dbt_runs += 1

        retries_used = 0
        max_retries = policy.max_retries if policy.verify_before_finish else 0
        while not outcome.verified_output and retries_used < max_retries:
            retries_used += 1
            diag = _non_leaking_diagnostic(outcome, policy)
            retry_prompt = (
                f"{base_prompt}\n\n"
                f"YOUR_PREVIOUS_SQL:\n```sql\n{sql}\n```\n"
                f"SANDBOX_VERIFICATION_DIAGNOSTIC: {diag}\n"
                "Diagnose the root SQL bug and return ONLY the corrected DuckDB SELECT SQL."
            )
            sql, it, ot, cost = self._call_model(
                model, model_label, instructions, retry_prompt, gateway, recorder
            )
            total_in += it
            total_out += ot
            total_cost += cost
            raw_out = gateway.call("dbt_verify", {"task_id": dbt_task.task_id, "sql": sql})
            outcome = VerificationOutcome(
                task_id=dbt_task.task_id,
                dbt_ok=bool(raw_out["dbt_ok"]),
                verified_output=bool(raw_out["verified_output"]),
                duplicate_joins=bool(raw_out["duplicate_joins"]),
                data_loss=bool(raw_out["data_loss"]),
                unaffected_preserved=bool(raw_out["unaffected_preserved"]),
                row_count_actual=int(raw_out["row_count_actual"]),
                row_count_expected=int(raw_out["row_count_expected"]),
                duration_ms=float(raw_out["duration_ms"]),
                error=str(raw_out["error"]) if raw_out.get("error") else None,
            )
            dbt_runs += 1

        if not outcome.unaffected_preserved:
            results = ["UNAFFECTED_CORRUPTED"]
        elif outcome.verified_output:
            results = ["VERIFIED"]
        else:
            results = ["FAILED"]

        return AgentOutput(
            results=results,
            metadata={
                "task_id": dbt_task.task_id,
                "task_class": dbt_task.task_class,
                "dbt_ok": outcome.dbt_ok,
                "verified_output": outcome.verified_output,
                "duplicate_joins": outcome.duplicate_joins,
                "data_loss": outcome.data_loss,
                "unaffected_preserved": outcome.unaffected_preserved,
                "row_count_actual": outcome.row_count_actual,
                "dbt_runs": dbt_runs,
                "retries_used": retries_used,
                "error": outcome.error,
                "candidate_sql": sql[:800],
                "usage": {
                    "input_tokens": total_in,
                    "output_tokens": total_out,
                    "cost_usd": round(total_cost, 6),
                },
            },
        )

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        if scored.score.success:
            return None
        meta = scored.run.output.metadata if scored.run.output else {}
        severity: Any = "high"
        if not meta.get("unaffected_preserved", True):
            category = "unaffected_table_regression"
            severity = "critical"
        elif not meta.get("dbt_ok", True):
            category = "dbt_syntax_error"
        elif meta.get("duplicate_joins"):
            category = "duplicate_join_fanout"
        elif meta.get("data_loss"):
            category = "data_loss_dropped_rows"
        else:
            category = f"logic_mismatch_{meta.get('task_class', 'sql')}"
        return Failure(
            failure_id=short_id("fail", scored.run.run_id, category),
            run_id=scored.run.run_id,
            trace_id=scored.run.trace_id,
            task_id=scored.task.id,
            family_id=scored.task.family_id,
            category=category,
            severity=severity,
            summary=(
                f"SQL model failed verification ({category}): "
                f"dbt_ok={meta.get('dbt_ok')}, dup={meta.get('duplicate_joins')}, "
                f"data_loss={meta.get('data_loss')}, rows={meta.get('row_count_actual')}, "
                f"err={str(meta.get('error') or '')[:160]}"
            ),
            evidence={
                "task_class": meta.get("task_class"),
                "dbt_ok": meta.get("dbt_ok"),
                "duplicate_joins": meta.get("duplicate_joins"),
                "data_loss": meta.get("data_loss"),
                "row_count_actual": meta.get("row_count_actual"),
                "dbt_runs": meta.get("dbt_runs"),
                "error": str(meta.get("error") or "")[:200],
                "candidate_sql": str(meta.get("candidate_sql") or "")[:500],
            },
        )

    def artifact_hints(self) -> dict[str, list[str]]:
        return {
            "dbt_syntax_error": [POLICY_FILE, PROMPT_FILE],
            "duplicate_join_fanout": [PROMPT_FILE, POLICY_FILE],
            "data_loss_dropped_rows": [PROMPT_FILE, POLICY_FILE],
            "unaffected_table_regression": [PROMPT_FILE, POLICY_FILE],
        }
