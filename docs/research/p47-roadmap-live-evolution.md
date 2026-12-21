# P47 — Closed-Loop Live LLM Meta-Evolution vs Human Repair (`ROADMAP.md` Core Experiment)

- **Epic:** `#191` (`P47`, sub-issues `#192`, `#193`, `#194`)
- **Runner:** [benchmark_p47_roadmap.py](../../scripts/benchmark_p47_roadmap.py)
- **Adapter & Suite:** [dbt_duckdb_adapter.py](../../hel/adapters/dbt_duckdb_adapter.py), [dbt_duckdb_suite.py](../../hel/adapters/dbt_duckdb_suite.py), [llm_proposer.py](../../hel/evolution/llm_proposer.py)
- **Frozen summary:** [summary.json](p47-roadmap/summary.json)
- **Primary executor:** `openai:gpt-4o-mini` (frozen in `model.yaml`)
- **Meta-Proposer:** `openai:gpt-4o` (`PydanticAIProposer` with `P45` `lineage_memory=True`, `archive_size=4`, `P46` `mutation_guard`)
- **Cross-model transfer executor:** `anthropic:claude-haiku-4-5-20251001` (zero-shot, no re-evolution)
- **Splits:** `30` disjoint DuckDB + `dbt-duckdb` SQL transformation-repair families across `6` failure classes (`10 DEV` + `20 unseen SELECTION`; offline verified `30/30` broken fail and `30/30` reference pass)
- **Total measured live API spend:** `\$0.096944` (`\$0.029494` discovery + `\$0.067450` evaluation & transfer; hard cap `\$3.00`)

## 1. Headline Verdict (Honest Negative Result for Automated Evolution)

**On the primary `ROADMAP.md` comparison (`hel_evolved` vs `human_repair`), the competent human-authored harness decisively beat live automated LLM meta-evolution (`20/20` vs `14/20`, `-30.0 pp`, paired bootstrap 95% CI `[-50.0, -10.0]` pp, exact two-sided McNemar `p = 0.03125`).**

Per `ROADMAP.md`, we retain the baseline for automated evolution, publish the complete failure analysis below, and do **not** retune on the opened `SELECTION` set.

## 2. A/A Noise Calibration (`openai:gpt-4o-mini`, 20 Unseen `SELECTION` Families)

| Repeat | Verified Outputs | Pass Rate | `dbt run` OK | Data Loss | Cost (USD) |
|---|---:|---:|---:|---:|---:|
| Repeat 0 (`original`) | 14 / 20 | 70.0% | 20 / 20 | 3 | \$0.001524 |
| Repeat 1 (`original`) | 13 / 20 | 65.0% | 19 / 20 | 3 | \$0.001520 |
| **Paired A/A delta** | **-1** | **`-5.0 pp`** | `2 wins / 3 losses / 15 ties` | — | 95% CI `[-25.0, +15.0]` pp, `p = 1.0` |

Two critical baseline observations:
1. `original` compiled **`20/20` green `dbt run` exit codes** on Repeat 0 while silently shipping corrupted data on **`6/20` (30%)** unseen transformations.
2. Even with an unchanged harness, live `gpt-4o-mini` exhibits **`5` discordant flips** (`2` wins, `3` losses) between two identical runs on `20` SQL tasks — measuring this variance up front proved essential to diagnosing why evolution stalled.

## 3. Three-Arm Comparison on 20 Unseen `SELECTION` Families

### Primary Executor (`openai:gpt-4o-mini`)

| Arm | Verified Outputs | Pass Rate | `dbt run` OK | Duplicate Joins | Data Loss | Unaffected Regressions | `dbt` Runs | Inference Cost | Discovery Cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`original`** | 14 / 20 | 70.0% | 20 / 20 | 0 | 3 | 0 | 20 | \$0.001524 | \$0.000000 |
| **`human_repair`** | **20 / 20** | **100.0%** | 20 / 20 | **0** | **0** | **0** | 22 | \$0.003508 | human authoring |
| **`hel_evolved`** | 14 / 20 | 70.0% | 20 / 20 | 0 | 3 | 0 | 20 | \$0.001524 | \$0.029494 (`NO_CHANGE`) |

### Paired Statistical Comparisons (`openai:gpt-4o-mini`, 20 Independent Families)

| Comparison | Wins / Losses / Ties | Delta (pp) | Paired Bootstrap 95% CI (pp) | Exact McNemar `p` | Verdict |
|---|---:|---:|---:|---:|---|
| `human_repair` vs `original` | `6 / 0 / 14` | **`+30.0`** | **`[+10.0, +50.0]`** | **`0.03125`** | **Statistically significant human win** |
| `hel_evolved` vs `original` | `0 / 0 / 20` | `0.0` | `[0.0, 0.0]` | `1.00000` | `NO_CHANGE` (0 promoted candidates) |
| **`hel_evolved` vs `human_repair` (PRIMARY)** | **`0 / 6 / 14`** | **`-30.0`** | **`[-50.0, -10.0]`** | **`0.03125`** | **Human significantly outperformed HEL** |

### Zero-Shot Cross-Model Transfer (`anthropic:claude-haiku-4-5-20251001`, No Re-Evolution)

| Arm | Verified Outputs | Pass Rate | `dbt` Runs | Inference Cost | vs `original` |
|---|---:|---:|---:|---:|---|
| `original` | 17 / 20 | 85.0% | 20 | \$0.015174 | baseline |
| **`human_repair`** | **20 / 20** | **100.0%** | 21 | \$0.028971 | `+15.0 pp` (`3` wins, `0` losses, `p = 0.25`) |
| `hel_evolved` | 17 / 20 | 85.0% | 20 | \$0.015229 | `0.0 pp` (`NO_CHANGE`) |

## 4. Root-Cause Failure Analysis — Why Automated Evolution Lost to Human Repair

Inspecting `evolution_trace` ([summary.json](p47-roadmap/summary.json)) shows `5` distinct proposals tried across `2` rounds (`patience = 2`) by `openai:gpt-4o` (`proposer_spent_usd = \$0.0257`, `dev_eval_spent_usd = \$0.0038`, `selection_eval_spent_usd = \$0.0000`). Every proposal was rejected at `dev_smoke`:

| Round | Proposal Mechanism | DEV Delta | Rejection Reason (`dev_smoke`) |
|---:|---|---:|---|
| 1 | `Improved Error Handling` | `-10.0 pp` | `category grain_dedup regressed by -100.0 pp` |
| 1 | `Enhanced Verification` | `+0.0 pp` | `no improvement on DEV (+0.00 pp)` |
| 1 | `SQL Guidance Improvement` | `+0.0 pp` | `no improvement on DEV (+0.00 pp)` |
| 2 | `CTE for Pre-aggregation` | `-10.0 pp` | `aggregation_trap -50.0 pp; window_running -100.0 pp` |
| 2 | `Increase Retry Attempts` | `-20.0 pp` | `duplicate_join -50.0 pp; grain_dedup -100.0 pp` |

Three concrete, actionable engineering causes explain the loss:

1. **Single-repeat stochastic noise on a small 10-task `DEV` split:**
   Our A/A calibration measured `5/20` (`25%`) per-task flip probability on `gpt-4o-mini` across identical runs. On a `10`-task `DEV` split with `repeats = 1`, a single random flip swings total DEV score by `±10 pp` — easily drowning out a real `+10 pp` or `+20 pp` single-mechanism improvement.
2. **1-task categories turn ordinary noise into hard `-100 pp` vetoes:**
   `grain_dedup` and `window_running` each had only `1` task in `DEV`. A single stochastic failure on either task registered as a `-100.0 pp` category regression, immediately triggering HEL's `max_category_regression_pp` veto at `dev_smoke` before `SELECTION` could even be tested.
3. **Single-mechanism incremental edits vs holistic domain engineering:**
   `PydanticAIProposer` followed the `SYSTEM` rule ("each proposal tests ONE mechanism") and saw only the 1–2 failure traces that happened to fail on `DEV`, whereas `human_repair` injected a coherent 6-class SQL checklist AND simultaneously enabled verified sandbox retry (`max_retries: 1`, `include_parser_error: true`, `include_row_diagnostics: true`), reaching `20/20` on both `gpt-4o-mini` and `claude-haiku-4-5`.

### What DID Work (Genuine Positive Findings)

- **The HEL harness abstraction itself works across models:** Moving from `original` to `human_repair` using the exact same declarative `prompts/system.md` + `policy.yaml` + disposable `dbt-duckdb` verification sandbox lifted `gpt-4o-mini` from `14/20` to **`20/20` (`p = 0.03125`)** and transferred zero-shot to `claude-haiku-4-5` (`17/20 -> 20/20`) with **`0` duplicate joins, `0` data loss, and `0` unaffected-table regressions**.
- **Anti-regression safety gate worked:** Despite `5` noisy/regressing LLM proposals, HEL promoted **zero** degraded harnesses and spent only `\$0.0295` on discovery.
- **Live bug discovered and fixed:** Live `gpt-4o` emitted duplicate identical edits in one round, exposing a missing deduplication step in `LLMProposer`/`PydanticAIProposer` that is now fixed and covered by a regression test.

## 5. Concrete Requirements for Any Follow-Up Evolution Attempt (On a New Evaluation Set)

Per `ROADMAP.md`, further evolution tuning must use a **fresh evaluation set** and address the three root causes directly:
1. Set `repeats >= 2` (or `temperature=0`) for stochastic live executors during `DEV` smoke screening so a single coin flip cannot veto a valid repair.
2. Require at least `3–5` families per category in `DEV` (`>= 24–30` DEV families) before enforcing per-category regression vetoes at `dev_smoke`.
3. Evaluate whether allowing coupled prompt+policy proposals (or multi-parent crossover from `ParentArchive`) closes the gap to `human_repair`.
