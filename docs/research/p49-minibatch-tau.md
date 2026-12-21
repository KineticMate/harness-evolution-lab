# P49 — Live Verification of Stochastic Minibatch Screening on `τ-bench Retail`

- **Issue:** `#196` (`P49`)
- **Code:** [screening.py](../../hel/evolution/screening.py) (`strategy="minibatch"`), [round.py](../../hel/evolution/round.py) (`screening_seed_offset`), [test_minibatch_screening.py](../../tests/test_minibatch_screening.py) (`4/4` passing)
- **Benchmark runner:** [benchmark_p49_minibatch_tau.py](../../scripts/benchmark_p49_minibatch_tau.py)
- **Frozen summary:** [summary.json](p49-minibatch-tau/summary.json)
- **Total measured spend (final clean 6-round run):** `\$0.4750` (`\$0.2440` discovery + `\$0.2310` held-out test)

## 1. Headline Result (Honest Negative Finding — Full-DEV HEL Beat Naive Minibatch)

**Enabling naive `6`-task minibatch pre-screening on live `τ-bench Retail` did NOT beat full-DEV HEL (`18/62`) or full-surface DSPy GEPA (`20/62`).** Instead, it filtered out all `7/7` proposals across `3` rounds (`patience=3`), returned **`NO_CHANGE`** (spending only `\$0.244` on discovery), and kept the unchanged baseline (`10/62` on that repeat vs `13/62`–`14/62` on earlier A/A repeats).

| Arm on `τ-bench Retail` (`62` held-out tasks) | Promoted? | Held-Out Score | Discovery Cost | Inference Cost |
|---|---|---:|---:|---:|
| Baseline (`P48` A/A r0 / r1) | — | 13/62 (21.0%) / 14/62 (22.6%) | \$0.00 | \$0.24 |
| **HEL Minibatch (`P49`, size=6, keep=1)** | **No (`NO_CHANGE`, 7/7 screened out)** | **10/62 (16.1%, unchanged baseline)** | **\$0.24** (`102` calls) | \$0.23 |
| Human Fix (`P48`) | frozen | 17/62 (27.4%) | human time | \$0.31 |
| **HEL Full-DEV (`P48`)** | **Yes (Round 1 `WINNER`)** | **18/62 (29.0%)** | **\$0.67** (`300` calls) | **\$0.23** |
| **DSPy GEPA Full-Surface (`P48`)** | **Yes (16 Pareto iterations)** | **20/62 (32.3%)** | \$0.99 (`300` calls) | \$0.24 |

## 2. Why Naive Minibatch Failed Here (3 Concrete Engineering Causes)

1. **Mismatch between what the proposer saw vs what the minibatch tested (key difference vs DSPy GEPA):**
   In `DSPy GEPA`, the reflection LM inspects the **exact 4 failed traces** of the current minibatch and proposes an edit targeted to those 4 tasks, then checks whether it improved *those same 4 tasks*. In our naive `minibatch` screen, `PydanticAIProposer` saw a summary of all `30` `DEV` tasks and proposed edits targeting other failures — which then scored `0` or `-1` on `6` unrelated tasks and were discarded.
2. **Low signal-to-noise on a 6-task minibatch when baseline is ~10% (`3/30`):**
   Every minibatch contained only `1` passing control (`tau-train-126`) and `5` hard failures. On `6/7` proposals, a single stochastic flip on that `1` control produced `success_delta = -1.0`, immediately killing the candidate before full `DEV`.
3. **Screened-out candidates were omitted from `history` (`round.py`):**
   Because `screened_out` verdicts do not emit `Attempt` records into `history`, Rounds 2 and 3 ran without seeing why Round 1's proposals were dropped, exhausting `patience = 3` cleanly at `\$0.244`.

## 3. Infrastructure Bug Caught & Value Delivered

- **Phantom budget reservation bug surfaced:** In an earlier aborted run (`\$2.50` cap), `harnesses/tau-retail-agent/harness.yaml` declared `max_cost_units: 0.50` (sized for Claude Opus). With `max_workers=4`, `reserve_declared` locked `4 × \$0.50 = \$2.00` in-flight simultaneously, stopping evolution at `\$0.52` actual spend. Sizing `max_cost_units: 0.05` for `gpt-4o-mini` resolved the false cap immediately.
- **Minibatch engine itself works and is tested (`4/4` unit tests):** `Screening(strategy="minibatch")` works cleanly on stochastic adapters with rotating `seed_offset`, zero breakage to existing scopes, and massive cost savings (`\$0.24` vs `\$0.67`), **when** baseline pass rates are moderate or the proposer is coupled to the exact minibatch traces (the next architectural refinement for `P49`).
