# P14.2 · HEL and GEAR offline parity

**2026-12-16 · PASS for parity · NO_WINNER · USD 0.00**

The two controllers produced exactly matching rankings in all 468 paired
observations. HEL used incumbent selection and proposal ranking. GEAR ran
the upstream Python RandomSearch loop at revision 8759626. Both were
restricted to one fixed proposal and the same deterministic search executor.
The gain measures the effect of enabling the common negation filter. This run
leaves the choice between search strategies open.

## Measured results

| Engine | Seed | Baseline | Filter enabled | Gain | Worse tasks |
|---|---:|---:|---:|---:|---:|
| HEL | 11 | 68/117 | 94/117 | +22.22 pp | 0 |
| GEAR | 11 | 68/117 | 94/117 | +22.22 pp | 0 |
| HEL | 29 | 68/117 | 94/117 | +22.22 pp | 0 |
| GEAR | 29 | 68/117 | 94/117 | +22.22 pp | 0 |

There were 117 distinct synthetic public DEV tasks in 39 families. The two
seeds reproduced identical rankings. The primary metric averages family
success equally. It rose from 58.12% to 80.34% in each arm. The paired
family bootstrap interval for that change is +10.26 to +35.90 pp at 95%
confidence, with 10,000 resamples and seed 1729. The observed change exceeds
the five-point reporting threshold. Power was not established. The paired
HEL minus GEAR difference was 0.00 pp in both states, with a degenerate
[0, 0] interval because every pair matched. Repeating deterministic rankings
does not add independent families or establish equivalence on other problems.

| Task category | Baseline passes | Candidate passes |
|---|---:|---:|
| Negative constraint | 0/27 | 26/27 |
| Vocabulary | 15/27 | 15/27 |
| Broad intent | 11/21 | 11/21 |
| Exact product | 21/21 | 21/21 |
| Multiple variants | 21/21 | 21/21 |

All 26 gains came from negative constraints. Each block had 48 protected
tasks. None regressed. Forbidden catalog hits fell from 58 to 3 per seed
and engine, with zero new hits. The remaining protected failure was
`plastic-free mailer bags`. Both versions returned p017, p018 and p019.
The filter checks title and material. Those products use “Poly” and
“polyethylene” there, while “plastic” appears in the description. Future
experiments could test material aliases, vocabulary expansion and broad
queries. None of those changes entered this study.

## Effort and limits

| Measurement across both seeds | HEL | GEAR |
|---|---:|---:|
| Completed attempts / allowed | 2/2 | 2/2 |
| Task executions / allowed | 468/468 | 468/468 |
| Local catalog lookups | 468 | 468 |
| Simulated lookup units | 497.80 | 497.80 |
| Sum of executor block times | 0.5944 s | 0.5940 s |
| Sum of controller times | 0.0035 s | 0.0997 s |
| Sum of provisioning times | 0.7862 s | 0.5109 s |
| Failed attempts / retries | 0 / 0 | 0 / 0 |
| Provider calls / spend | 0 / USD 0 | 0 / USD 0 |

The full run took 2.43 seconds against a shared 1,800-second ceiling. The
external evaluator scored 936 observations in 0.0065 seconds. Each baseline
block used 124.72 simulated units and each candidate block used 124.18.
Processes ran concurrently and initialization includes cold starts. These
timings do not support a speed ranking. No human labor or local hardware
cost was priced. No model calls, selection or sealed queries, promotion or
deployment occurred. A live P14.3 study remains a separate decision.

## Audit trail

See the [method and review](method.md), [runner manifest](manifest.json),
[attempt journal](journal.json) and [full metrics](summary.json). The
[journal](journal.json) binds all eight blocks to the two distinct sets of
rankings, stored once per state in [baseline](baseline.jsonl) and
[candidate](candidate.jsonl). Original per-attempt receipts remain in
`artifacts/studies/p14-parity-v1` locally. Recompute the scores, paired
intervals and totals from the archived rankings without rerunning the engines.

```bash
.venv/bin/pytest -q tests/test_p14_archive.py
```
