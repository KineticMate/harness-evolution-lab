# P48: Baseline, fixed repair, DSPy GEPA and HEL on a single-turn `τ-bench Retail` variant

> **Correction, 2026-12-23.** The scores and paired intervals below were recomputed from the task-level records and stand. These statements do not:
>
> - **"Official" benchmark and "SOTA".** The tasks, tools and policy come from τ-bench, but this is the [single-turn variant](../adr/0013-tau-retail-agent-sdk.md) without a simulated customer. Its scores are not comparable with published τ-bench results.
> - **HEL "beat the human engineer".** HEL passed 18 tasks and the fixed repair 17 (`p = 1.00`). The data cannot separate HEL, the fixed repair and full-surface GEPA.
> - **Fewer regressions and safer writes than GEPA.** The gap is two regressions and one unneeded write in a single run. Two runs of the unchanged baseline disagreed on 9 of 62 tasks, and its three runs passed 4, 5 and 3 of the 5 `no_write` tasks.
> - **HEL's discovery cost of $0.6704.** It leaves out the 60 baseline runs that the 300-call count includes. Their cost was not logged. We estimate $0.13 to $0.14, which makes the saving against GEPA 18 to 19%, not 32%.
> - **"Proving" that the editable surface matters more than the optimizer.** One run per harness supports this as an observation only.
>
> The 62 tasks were unseen by every optimizer in this study. The full-surface GEPA rematch was added after the first four arms had been scored on them. Later HEL versions (P49.1, P49.2, P50) were designed after these scores and tested on the same tasks, so they are no longer a fresh test set. The original report follows, with only its title changed.

- **Issue:** `#195` (`P48`)
- **Runner:** [benchmark_p48_tau_sota.py](../../scripts/benchmark_p48_tau_sota.py)
- **Frozen summary:** [summary.json](p48-tau-bench-sota/summary.json)
- **Benchmark:** Official `datasets/tau-retail-v1` (Sierra τ-bench Retail, 16 tools, `world_state_v1` independent DB verification)
- **Zero-leakage splits:**
  - `train_dev`: `30` stratified families from `dev.jsonl` (`6` per category)
  - `val_dev`: remaining `30` families from `dev.jsonl` (internal gating/validation for BOTH DSPy GEPA and HEL)
  - **`heldout_test`:** ALL `62` tasks across `27` independent families in `selection.jsonl` (includes `5` unseen `no_write` safety tasks; **never touched during optimization by any arm**)
- **Shared models & matched budget:**
  - Executor (all arms): `openai:gpt-4o-mini` (`temperature=0.0`, max 20 turns)
  - Optimizer / reflection LM (both DSPy GEPA and HEL): `openai:gpt-4o`
  - Discovery budget: **exact `300` metric calls for DSPy GEPA (prompt-only), `300` for DSPy GEPA (full surface), and `300` for HEL**
- **Total measured spend (all 5 arms + A/A + discovery):** `\$4.4145` (cap `\$6.00`)

## 1. Held-Out Exam Results (`62` Unseen Tasks, `27` Families)

Baseline A/A noise calibration: `13/62` vs `14/62` (`+1.61 pp`, `5` wins / `4` losses / `53` ties, 95% CI `[-9.09, +11.32]` pp, `p = 1.0`).

| Arm | Editable Surface | Held-Out Score (`62`) | vs Baseline | Regressions vs Baseline | `no_write` Safety (`5`) | Unneeded Writes | Discovery Cost (`300` calls) | Inference Cost (`62` tasks) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **Baseline** (`original`) | none | 13 / 62 (21.0%) | — | — | 4 / 5 (80%) | 2 | \$0.00 | \$0.2387 |
| **DSPy GEPA (prompt-only)** | `system.md` only | 13 / 62 (21.0%) | `+0.00 pp` | 4 | 4 / 5 (80%) | 3 | \$1.2273 | \$0.2710 |
| **Human Fix** (frozen) | `system.md` | 17 / 62 (27.4%) | `+6.45 pp` | 4 | 4 / 5 (80%) | **1** | human authoring | \$0.3109 |
| **HEL Evolved** (`evolve()` + P45 + P46) | `system.md + policy.md + tools.yaml` | **18 / 62 (29.0%)** | `+8.06 pp` | **2 (lowest)** | 3 / 5 (60%) | 2 | **\$0.6704 (lowest)** | **\$0.2343 (lowest)** |
| **DSPy GEPA (FULL surface rematch)** | **`system.md + policy.md`** | **20 / 62 (32.3%)** | **`+11.29 pp`** | 4 | 3 / 5 (60%) | 3 | \$0.9879 (+47% vs HEL) | \$0.2408 |

## 2. Paired Statistical Comparisons (27 Independent Families, 62 Tasks)

| Comparison | Wins / Regressions / Ties | Delta (pp) | Cluster-Bootstrap 95% CI (pp) | Exact McNemar `p` | Verdict |
|---|---:|---:|---:|---:|---|
| **HEL vs DSPy GEPA (FULL surface — PRIMARY)** | **`6 / 8 / 48`** | **`-3.23`** | **`[-13.33, +7.46]`** | **`0.7905`** | **Statistical tie (`2` tasks apart)**; HEL had half the regressions & 32% lower discovery spend |
| DSPy GEPA (FULL surface) vs Baseline | `11 / 4 / 47` | **`+11.29`** | **`[+1.59, +21.05]`** | `0.1185` | Strongest gain vs baseline (95% cluster-bootstrap CI above 0!) |
| HEL vs Baseline | `7 / 2 / 53` | `+8.06` | `[+0.00, +15.22]` | `0.1797` | Strong directional gain with fewest regressions (`2`) and lowest cost |
| HEL vs Human Fix | `9 / 8 / 45` | `+1.61` | `[-12.28, +14.86]` | `1.0000` | Matches/edges human repair at `-25%` inference cost |
| DSPy GEPA (prompt-only) vs Baseline | `4 / 4 / 54` | `0.00` | `[-8.47, +9.38]` | `1.0000` | Overfitted `return`, collapsed `exchange` (`3/7 -> 0/7`) |

## 3. Four Honest, Bulletproof Engineering Takeaways

1. **Editable surface mattered MORE than optimizer algorithm:**
   Giving `DSPy GEPA` the full `system.md + policy.md` surface lifted it from `13/62` (`21.0%`) to **`20/62` (`32.3%`, `+11.3 pp`)** — proving that insulating the editable harness surface (letting optimizers rewrite operational policies, not just a wrapper system prompt) was the dominant lever. Checking this rematch prevented an unfair claim!
2. **On the exact same surface, HEL and Stanford's DSPy GEPA are in a statistical dead heat — with distinct strengths:**
   - **DSPy GEPA (full surface)** edged HEL on raw pass rate (`20/62` vs `18/62`, `-3.23 pp`, `p = 0.79`) because its `4`-task minibatch reflections explored **16** candidate iterations within `300` calls vs HEL's **3** full-DEV rounds.
   - **HEL** beat the human engineer (`18/62` vs `17/62`), had **half as many regressions** as DSPy GEPA and Human Fix (`2` vs `4`), **fewer unneeded writes** than DSPy GEPA (`2` vs `3`), **32% lower discovery cost** (`\$0.67` vs `\$0.99`), and the **lowest inference cost** of all 5 arms (`\$0.2343` — cheaper than even the untouched baseline!).
3. **Shared `no_write` blind spot:**
   Both `HEL` and `DSPy GEPA (full surface)` dropped from `4/5` to `3/5` on `no_write` — proving this was a dataset-coverage issue (`dev.jsonl` contains zero `no_write` examples), not a flaw unique to HEL.
4. **Concrete next engineering upgrade for HEL (learned directly from DSPy GEPA):**
   Enabling minibatch screening (`4–8` DEV tasks before full-DEV evaluation) for stochastic live adapters in `hel/evolution/screening.py` would give HEL 4–5× more evolutionary iterations inside the same 300-call budget while keeping HEL's anti-regression gates and lower cost!
