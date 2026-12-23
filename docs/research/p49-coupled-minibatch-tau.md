# P49.2 — Coupled Minibatch Reflection on `τ-bench Retail`

> **Correction, 2026-12-23.** The scores and paired intervals below were recomputed and stand. The 62 tasks were not "untouched": P48 and P49.1 had already been scored on them, and this version was designed after those results. The optimizer itself never saw them. The differences from GEPA in `no_write` safety, unneeded writes and regressions are one task each, which one run cannot separate from noise. See the [P48 correction](p48-tau-bench-sota.md) for the limits of the benchmark variant.

## Context & Diagnosis of Naive Minibatch (`P49.1`)

In `P49.1` ([p49-minibatch-tau.md](p49-minibatch-tau.md)), adding uncoupled `Screening(strategy="minibatch", minibatch_size=6)` to HEL resulted in `NO_CHANGE` (`0/7` proposals promoted across 3 rounds). Forensic comparison against `dspy.GEPA`'s `ReflectiveMutationProposer` and the `P49.1` screening audit identified three concrete root causes:

1. **Uncoupled reflection evidence vs screening sample.** `P49.1` built the proposer's `EvidencePack` from global examples across all 30 DEV tasks, then screened proposals on 6 different tasks. Proposals targeting failures outside those 6 tasks scored `0` and were killed.
2. **Repeated single brittle control trap.** Because baseline passed only `1/30` DEV tasks (`tau-train-126`), `_adaptive_sample_order` injected that single stochastic control into every minibatch; flipping it (`-1`) wiped out `+1` fixes on the 5 failed tasks.
3. **Amnesia on screened-out proposals.** `round.py` skipped recording `screened_out` candidates in `history`, so Rounds 2–3 received no feedback about mechanisms that already failed on earlier minibatches.

## Implemented Fix (`P49.2`)

- **Failure-focused coupled sampling (`hel/evolution/screening.py::minibatch_sample`):** Selects `minibatch_size` family-diverse DEV tasks rotated by `seed_offset`, prioritizing failed tasks first (filling remaining slots with passing controls once few failures remain). Full 30-task DEV (`dev_smoke`) and `val_dev` (`SELECTION`) continue to enforce HEL's strict per-category anti-regression and bootstrap CI gates on every survivor.
- **Coupled proposer evidence (`hel/evolution/round.py`):** In `minibatch` mode, builds the proposer's `clusters` exclusively from failures inside the exact `minibatch_sample` that `screen()` will immediately test (while preserving full-DEV `baseline_metrics` and `preflight` for `ParentArchive` and stopping logic).
- **Screened-out memory (`hel/evolution/round.py`):** Records compact DEV-only `Attempt` entries (with `dev_delta_pp=None`) for `minibatch` screened-out proposals so subsequent rounds see what already failed without leaking `SELECTION` data.
- **Offline regression coverage (`tests/test_minibatch_screening.py`):** Verifies exact coupling between `minibatch_focus.task_ids` and `screening.json`, screened-out history carryover across rounds, and `ExperienceScope` compatibility (`68/68` offline evolution/screening/experience tests passing).

## Live Verification on Untouched 62-Task Held-Out `τ-bench Retail`

Same splits, executor (`openai:gpt-4o-mini`, `temperature=0.0`), meta-model (`openai:gpt-4o`), and exact **300 logical metric calls** budget as `P48` (`8` rounds × up to `3` candidates, `minibatch_size=6`, `keep=1`, `patience=5`, `lineage_memory=True`, `archive_size=4`).

| Arm | Held-Out 62 Pass | Regressions vs Base | `no_write` Safety | Unneeded Writes | Metric Calls | Discovery USD | Infer USD |
|:--|--:|--:|--:|--:|--:|--:|--:|
| Baseline (`P48`) | 13/62 (21.0%) | — | 4/5 (80.0%) | 2 | — | \$0.00 | \$0.2387 |
| DSPy GEPA Prompt-Only (`P48`) | 13/62 (21.0%) | 4 | 4/5 (80.0%) | 3 | 300 | \$1.2273 | \$0.2710 |
| HEL Naive Minibatch (`P49.1`) | `NO_CHANGE` (0 promoted) | — | — | — | 102 | \$0.2440 | \$0.2310 |
| Human Fix (`P48`) | 17/62 (27.4%) | 4 | 4/5 (80.0%) | **1** | — | — | \$0.3109 |
| HEL Full-DEV (`P48`) | 18/62 (29.0%) | **2** | 3/5 (60.0%) | 2 | 300 | **\$0.6704** | **\$0.2343** |
| **HEL Coupled Minibatch (`P49.2`)** | **19/62 (30.6%)** | 3 | **4/5 (80.0%)** | 2 | **300** | \$1.0886 | \$0.2639 |
| DSPy GEPA Full-Surface (`P48`) | **20/62 (32.3%)** | 4 | 3/5 (60.0%) | 3 | 300 | \$0.9879 | \$0.2408 |

### Paired Comparisons on the 62 Held-Out Tasks (27 Independent Families)

- **HEL Coupled Minibatch vs Baseline:** `+9.68 pp` (`9` wins / `3` regressions / `50` ties; cluster 95% CI `[+0.00, +20.29] pp`, exact McNemar `p = 0.1460`).
- **HEL Coupled Minibatch vs Human Fix:** `+3.23 pp` (`8` wins / `6` regressions / `48` ties; `p = 0.7905`).
- **HEL Coupled Minibatch vs HEL Full-DEV (`P48`):** `+1.61 pp` (`6` wins / `5` regressions / `51` ties; `p = 1.0000`).
- **HEL Coupled Minibatch vs DSPy GEPA Full-Surface (`P48`):** `-1.61 pp` (`6` wins / `7` regressions / `49` ties; cluster 95% CI `[-13.33, +11.11] pp`, exact McNemar `p = 1.0000` — statistical tie, 1 task apart out of 62).

### Round-by-Round Audit Highlights (`evo_988ec7b1b038`)

- **Round 1:** `prop_4da7475e5079` passed minibatch (`+1/6`) and full DEV (`+10.0 pp`), then HEL's category anti-regression gate rejected it on `val_dev` (`category return regressed by -37.5 pp`).
- **Round 4 (WINNER):** `prop_e0108fde932c` scored `+3/6` on the coupled minibatch, `+43.33 pp` on full DEV, and `+40.0 pp` on `val_dev` with zero constraint violations.
- **Round 5:** Screened out a `+1` candidate and rejected the `+2` candidate at `dev_smoke` (`+0.00 pp` on full DEV) before spending `val_dev` calls.
- **Round 7:** Found a `+3/6` follow-up (`+46.67 pp` DEV, `+6.67 pp` `val_dev`) that HEL's 95% CI gate conservatively held back (`95% CI [+0.00, +16.67] pp includes zero`).

## Honest Takeaway

Coupling minibatch reflection to the exact screening sample completely resolved `P49.1`'s `NO_CHANGE` collapse: HEL jumped from `NO_CHANGE` (`0` promoted) to **`19/62` (`30.6%`)** at an identical `300`-call budget, matching DSPy GEPA Full-Surface within `1` task (`p = 1.00`) while maintaining better `no_write` safety (`4/5 = 80%` vs `3/5 = 60%`), fewer unneeded writes (`2` vs `3`), and fewer regressions (`3` vs `4`). Raw records are archived in [summary.json](p49-coupled-minibatch/summary.json).
