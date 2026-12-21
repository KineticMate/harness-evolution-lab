# P39 — Isolated DuckDB + `dbt` SQL Transformation Repair Benchmark

- **Issues:** `#160` (`P39`), `#161` (`P39.1`), `#162` (`P39.2`), `#163` (`P39.3`)
- **Runner:** [dbt_duckdb_runner.py](../../hel/adapters/dbt_duckdb_runner.py)
- **Offline verification tests:** [test_dbt_duckdb_runner.py](../../tests/test_dbt_duckdb_runner.py) (`4/4` passing; all `12/12` broken models fail, all `12/12` reference models pass)
- **Live benchmark script:** [benchmark_p39_dbt.py](../../scripts/benchmark_p39_dbt.py)
- **Frozen summary:** [summary.json](p39-dbt-duckdb/summary.json)
- **Total measured live API spend:** `\$0.015997` (hard cap `\$4.00`)

## 1. Execution Sandbox & Scope Boundary

Each candidate SQL evaluation runs inside a fresh disposable temporary directory containing a freshly seeded DuckDB database (`warehouse.duckdb`) and minimal `dbt-duckdb` project:

- **Credential stripping:** `dbt run` executes in a sanitized subprocess (`_sanitized_env`) with provider/cloud keys (`OPENAI_*`, `ANTHROPIC_*`, `GEMINI_*`, `GOOGLE_*`, `AWS_*`, `GH_*`, `GITHUB_*`, `STRIPE_*`, `HF_*`) removed and telemetry disabled (`DBT_SEND_ANONYMOUS_USAGE_STATS=false`), bounded by a hard `30s` wall timeout.
- **Hidden oracle outside workspace:** Reference SQL and expected canonical rows are computed before dbt runs and never written into the dbt workspace; the agent sees only table DDL, task instructions, and the broken model SQL.
- **Unaffected-table canary:** Every database seeds `main.audit_unaffected_ledger`; an independent read-only connection verifies its SHA-256 hash before and after `dbt run`.
- **Explicit boundary:** All results apply strictly to local disposable **DuckDB + `dbt-duckdb`** workspaces (Docker daemon was unavailable on this host). **Zero Snowflake, BigQuery, or production warehouse claims** are made.

## 2. Frozen Dataset Structure

`12` independent SQL/dbt transformation families spanning four production failure classes (`duplicate_join`, `null_handling`, `data_loss`, `grain_dedup`):

- **DEV (`4` families):** `dev_01_fanout_orders`, `dev_02_null_discount`, `dev_03_left_join_filter`, `dev_04_latest_shipment`.
- **Unseen SELECTION (`8` families, evaluated live):** `sel_01_invoice_fanout`, `sel_02_null_margin`, `sel_03_free_tier_retention`, `sel_04_scd_latest_price`, `sel_05_refund_double_count`, `sel_06_currency_fx`, `sel_07_dau_dedup`, `sel_08_inventory_balance`.

## 3. Paired Live-Model Results on 8 Unseen `SELECTION` Families

We compare two harnesses on identical tasks:

1. **`naive_single_shot`:** standard SQL repair prompt, single generation, verified afterward.
2. **`hel_verified_loop`:** structured grain/fan-out/NULL/dedup checklist + sandbox execution with up to `1` retry driven strictly by non-leaking structural diagnostics (`dbt_ok`, `verified_output`, `duplicate_joins`, `data_loss`, `unaffected_preserved`, `row_count_actual`).

| Model | Arm | Verified Outputs | Pass Rate | `dbt run` OK | Duplicate Joins | Data Loss | Unaffected Regressions | Total `dbt` Runs | Tokens (in / out) | Cost (USD) | Paired 95% CI (pp) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `openai:gpt-4o-mini` | `naive_single_shot` | 4 / 8 | 50.0% | 8 / 8 | 0 | 1 | 0 | 8 | 1,689 / 560 | \$0.000590 | — |
| `openai:gpt-4o-mini` | `hel_verified_loop` | **7 / 8** | **87.5%** | 7 / 8 | 0 | 1 | 0 | 9 | 3,104 / 1,042 | \$0.001092 | `[-12.5, +87.5]` |
| `anthropic:claude-haiku-4-5` | `naive_single_shot` | 6 / 8 | 75.0% | 8 / 8 | 0 | 0 | 0 | 8 | 2,198 / 700 | \$0.005698 | — |
| `anthropic:claude-haiku-4-5` | `hel_verified_loop` | **8 / 8** | **100.0%** | 8 / 8 | 0 | 0 | 0 | 9 | 3,872 / 949 | \$0.008617 | `[0.0, +62.5]` |

## 4. Failure Diagnostics & Honest Lessons

1. **Green `dbt run` != correct data:** Across both models, `naive_single_shot` achieved `16/16` (`100%`) clean `dbt run` exit codes while silently shipping corrupted data on `6/16` tasks (`4/8` on `gpt-4o-mini`, `2/8` on `claude-haiku-4-5`):
   - **Silent many-to-many join fan-out:** Both models' naive arm failed `sel_01_invoice_fanout` and `sel_08_inventory_balance` by joining two child tables directly before `GROUP BY`, multiplying aggregates while keeping the right row count (`3/3`).
   - **Silent correlated-subquery data loss:** On `sel_04_scd_latest_price`, naive `gpt-4o-mini` shadowed the unaliased table name in a subquery, dropping half the products (`1/2` rows).
   - **Silent partial-refund double count:** On `sel_05_refund_double_count`, naive `gpt-4o-mini` left `SUM(c.gross_charge)` across joined refund rows.
2. **Closed-loop retry worked on Haiku (`sel_08_inventory_balance`):** `claude-haiku-4-5` failed attempt 1, received non-leaking sandbox verification feedback, and rewrote the query using pre-aggregated subqueries on attempt 2 to reach `8/8`.
3. **Honest regression on `gpt-4o-mini` (`sel_03_free_tier_retention`):** `naive_single_shot` passed while `hel_verified_loop` failed — `gpt-4o-mini` aliased its CTE as `as` (`LEFT JOIN active_subscriptions as`), a reserved DuckDB keyword. Because the truncated `dbt` stderr tail only showed the summary banner (`PASS=0 ERROR=1`) rather than the DuckDB parser error line, the retry repeated the invalid alias. Exposing the exact DuckDB parser error line in diagnostics is an immediate concrete improvement.
4. **Statistical power caveat:** With `n = 8` unseen families, paired cluster-bootstrap 95% CIs remain wide (`[-12.5, +87.5]` pp and `[0.0, +62.5]` pp). Treating this as a pilot study rather than a high-power significance proof is required; scaling to `30+` independent SQL families is the next step.
