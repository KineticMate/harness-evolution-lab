# P50 — NavSkill-Inspired DEV-Only Research Notebook on `τ-bench Retail`

> **Correction, 2026-12-23.** The scores below were recomputed and stand. The reading of them does not:
>
> - **The winning policy is truncated.** Its `policy.md` has 19 lines against 83 in the baseline and ends in `...`. The rules for cancelling, modifying, returning and exchanging orders are gone, and the gate did not catch it. This harness is not a release candidate, and the README leaves it out of the results table.
> - **"Lowest regression count of every arm".** One regression against two or three is within the noise of a single run. The interval is above zero against two of the three baseline runs. Against the second run it is `[-3.03, +16.67]` pp.
> - **One interval was wrong.** HEL Full-DEV against the baseline is `[+0.00, +15.22]` pp, as in P48. The table said `[-1.56, +17.74]` and is now fixed.
>
> This was the fourth study scored on the same 62 tasks. See the [P48 correction](p48-tau-bench-sota.md).

## Motivation & Implementation

Inspired by **NavRSI's `NavSkill`** (`arXiv:2612.25663`, Dec 2026), we added an opt-in, DEV-only evolving `ResearchNotebook` (`hel/evolution/notebook.py`) to `evolve()`. After each round, a bounded markdown synthesis (`<= 4,000` chars) distills **exclusively DEV evidence and sanitized DEV attempts** into four structured sections:

1. `## Current Bottleneck`
2. `## Verified Mechanisms (Retain)`
3. `## Abandoned Mechanisms (Do Not Repeat)`
4. `## Next Untested Hypotheses`

`SELECTION` and `SEALED` verdicts are structurally stripped before updating the notebook (`tests/test_research_notebook.py`).

## Controlled Single-Variable A/B Test (`P50` vs `P49.2`)

Exact same splits, executor (`openai:gpt-4o-mini`, `temperature=0.0`), meta-model (`openai:gpt-4o`), and screening config (`minibatch_size=6`, `keep=1`, `max_rounds=8`, `count=3`, `patience=5`, `lineage_memory=True`, `archive_size=4`) as `P49.2`, turning on `--notebook`.

| Arm | Held-Out 62 Pass | Regressions vs Base | 95% CI vs Base | `no_write` Safety | Metric Calls | Discovery USD | Infer USD |
|:--|--:|--:|:--|--:|--:|--:|--:|
| Baseline (`P48`) | 13/62 (21.0%) | — | — | 4/5 (80%) | — | \$0.00 | \$0.24 |
| Human Fix (`P48`) | 17/62 (27.4%) | 4 | — | 4/5 (80%) | — | — | \$0.31 |
| HEL Full-DEV (`P48`) | 18/62 (29.0%) | 2 | `[+0.00, +15.22]` | 3/5 (60%) | 300 | **\$0.67** | **\$0.23** |
| HEL Coupled Minibatch (`P49.2`) | **19/62 (30.6%)** | 3 | `[+0.00, +20.29]` | **4/5 (80%)** | 300 | \$1.09 | \$0.26 |
| **HEL Coupled Minibatch + Notebook (`P50`)** | 18/62 (29.0%) | **1 (lowest)** | **`[+2.13, +15.09]`** | **4/5 (80%)** | **282** | \$1.00 | \$0.24 |
| DSPy GEPA Full-Surface (`P48`) | **20/62 (32.3%)** | 4 | — | 3/5 (60%) | 300 | \$0.99 | \$0.24 |

## Honest Findings

- **Did the notebook push raw pass count past `20/62`?** **No.** All three full-surface automated runs on `gpt-4o-mini` (`18/62`, `19/62`, `18/62` for HEL; `20/62` for DSPy GEPA) cluster tightly at `~29–32%` — suggesting a declarative policy plateau for `gpt-4o-mini` on complex multi-action `mixed` (`0–1/13`) and detailed item-ID (`wrong_write_details: 18–19`) tasks.
- **What the notebook measurably improved:**
  - **Lowest regression count of every arm tested:** just **1 regression out of 62 tasks** (`6` wins / `1` loss / `55` ties), yielding the first HEL run with a **95% cluster bootstrap CI strictly above zero vs baseline (`[+2.13, +15.09] pp`)** while preserving `4/5 (80%)` `no_write` safety and cutting `wrong_target_writes` from `9` (`P49.2`) down to `5`.
  - **Faster convergence & higher proposal diversity:** promoted its winning edit in **Round 2** (vs Round 4 in `P49.2`), explored **15 distinct proposals** (vs 10 in `P49.2`), and finished under budget (`282` calls, `\$0.995` total discovery including `\$0.114` for 7 notebook syntheses).
- **Observed quirk for future refinement:** When `ParentArchive` revisits an earlier parent (Round 7), the notebook sees that branch's DEV rate (`3.33%`) rather than distinguishing global champion vs revisited branch rate. Explicitly tagging `parent_role: incumbent | archive_revisit` in the notebook input is a clean future follow-up.

Raw artifacts: [summary.json](p50-navskill-notebook/summary.json), [final_notebook.md](p50-navskill-notebook/final_notebook.md).
