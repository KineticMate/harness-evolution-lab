# P14.2b · Independent offline search

**2026-12-16. HEL and GEAR GEPA reached 44/50 on the new challenge in
every G5 trial. Random Search averaged 41.4/50.** HEL reached 44/50
in all five trials at G3. GEAR reached it in one trial at G3 and all five
at G4. G5 was the predeclared endpoint. This is a local research result
and carries no promotion or deployment decision.

## Trajectories

Each cell shows mean strict success across seeds 11, 29, 47, 71 and 97.
DEV contains 117 queries in 39 families. The new public challenge contains
50 queries in 25 families. Equal family sizes within each set make the
task and family means identical. G0 is the unmodified harness. Each later
row shows the incumbent after three more candidate evaluations. All 90
incumbents were fixed before any external score was computed.

| Generation | New HEL | New GEAR | New Random | DEV HEL | DEV GEAR | DEV Random |
|---|---:|---:|---:|---:|---:|---:|
| G0 | 80.0% | 80.0% | 80.0% | 58.12% | 58.12% | 58.12% |
| G1 | 86.0% | 86.0% | 80.4% | 80.34% | 80.34% | 58.80% |
| G2 | 86.0% | 86.0% | 81.6% | 88.03% | 88.03% | 64.79% |
| G3 | 88.0% | 86.4% | 82.0% | 89.74% | 88.38% | 66.67% |
| G4 | 88.0% | 88.0% | 82.0% | 89.74% | 89.74% | 68.21% |
| G5 | 88.0% | 88.0% | 82.8% | 90.09% | 90.09% | 68.72% |

### G5 by seed

Each entry gives the count of DEV passes followed by new challenge passes.

| Seed | HEL | GEAR | Random |
|---|---:|---:|---:|
| 11 | 105 / 44 | 105 / 44 | 96 / 44 |
| 29 | 106 / 44 | 105 / 44 | 79 / 41 |
| 47 | 105 / 44 | 105 / 44 | 78 / 40 |
| 71 | 106 / 44 | 107 / 44 | 79 / 41 |
| 97 | 105 / 44 | 105 / 44 | 70 / 41 |

## Why the final scores match

Only the **baseline** must agree. Each controller picked its own sequence
from 24 initial actions. With seed 11, HEL's first three candidates passed
94, 77 and 63 DEV tasks, GEAR's passed 94, 77 and 70, and Random's passed
68, 68 and 68. HEL and GEAR retained the negation filter first and vocabulary
expansion second across all seeds. Both eventually included higher description
weight. The vocabulary table itself was mined at G0 and stayed fixed.

Three of five paired G5 harness hashes differed. Their rankings differed
on 26 of 585 matched DEV cases and 9 of 250 matched new cases. For example,
on seed 29 the exact double-wall carton query returned different items below
the top result. Both placed the required item first. All ten HEL and GEAR
G5 runs passed the same 44 challenge queries. Their G5 DEV totals also
matched, with HEL ahead by one on seed 29 and GEAR ahead by one on seed 71.

Both recovered three negative-constraint tasks and one multi-variant task
on the new challenge, and lost no baseline passes. The large improvement
on DEV vocabulary did not raise new vocabulary success. The six remaining
failures include four negative constraints, of which three use a hyphenated
non- prefix. Forbidden hits fell from 13 to 8 per 50-query block. Zero
protected regressions therefore coexists with remaining errors.

The G5 difference against Random on the new challenge was +5.2 percentage
points for each guided strategy. The paired 95% family bootstrap interval was
[+0.4, +10.8] pp. HEL minus GEAR was 0 pp with [0, 0] because every paired
binary result matched. The interval conditions on five seeds, and the same
catalog and finite action vocabulary restrict generalization. One random
trial matched 44/50. There is no basis to select a universal winner.

## Equal execution budget and differing use of evidence

| Training across five trials | HEL | GEAR | Random |
|---|---:|---:|---:|
| Evaluated configurations including G0 | 80 | 80 | 80 |
| Distinct policy contents across seeds | 25 | 33 | 61 |
| Executed DEV tasks | 9,360 | 9,360 | 9,360 |
| Distinct candidate-task scores disclosed | 9,360 | 5,346 | 9,360 |
| Simulated DEV cost units | 10,004.10 | 10,004.56 | 9,995.72 |
| Search seconds including provisioning | 18.48 | 19.40 | 15.05 |

GEPA consulted 42.9% fewer individual outcomes because it screened
candidates in stages. The external evaluator still ran every full block.
There was no measured execution saving. Each method incurred another
1,500 external checks. All 32,580 observations were independently rescored.
The full study took 61.66 seconds, with zero retries and USD 0 API spend.

HEL used its native heuristic diagnosis and proposal ranking. GEPA used the
pinned upstream search loop with a local category-based planner. Random
sampled legal edits uniformly and retained improvements. All three used the
same deterministic executor. This measures the configured offline policies.
The [method](method.md) details the limits of the comparison.

## Evidence

* [Per-generation decisions and lineage](generations.csv) and [all candidates](candidates.csv)
* [Frozen protocol](protocol.json), [locked checkpoints](locked.json), [journal](journal.json)
* [Metrics and intervals](summary.json) and [independent verification](audit.json)

Full raw rankings, per-engine receipts and the interactive Polish report
are in the local artifact directory, excluded from version control. To
recheck the original receipts without rerunning the benchmark, use

```bash
.venv/bin/python -Bm scripts.audit_p14b artifacts/studies/p14b-v1
```
