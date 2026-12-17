# Noise calibration

`calibrate_noise` runs A/A controls. It evaluates one unchanged harness twice per
trial, with disjoint repeat indices. It reports the rate at which the selection
gate's hard constraints reject an unchanged harness, the mean absolute success
delta, and the task flip rate.

It does not count an unchanged harness failing the improvement evidence gate as a
false rejection. No unchanged harness should qualify for promotion.

For a stochastic adapter, a calibration of `n` trials requires
`2 * n * repeats * task_count` executions. Use only DEV or SELECTION. Do not query
the sealed split for calibration.

`hel eval noise --trials 20 --out report.json` calls `calibrate_noise` and writes
the JSON form of this result. One trial keeps the existing concise A/A output.

## Archived raw runs

`scripts/calibrate_archived_noise.py` reconstructs each expected fresh `run_id`
using the same harness SHA, fixture SHA, task ID, query and repeat index as
`runner.execute`. It then uses `load_run` and `score_run` only. It never executes
an agent or connects to a provider. It rejects missing runs, mismatched identities,
duplicate stochastic run IDs, incomplete or reordered task lists, private splits,
and samples from another fixture or harness.

The following archived search-v2 DEV sample was measured on 2026-12-16. It uses
harness `3efadd55…`, repeat indices 0 through 5, all 172 tasks and no run IDs more
than once. It is an old snapshot, therefore it describes that snapshot only.

```bash
.venv/bin/python scripts/calibrate_archived_noise.py \
  --artifacts artifacts \
  --harness-sha 3efadd55b14d9e00e92a3a679c7d319a5a56070231a6103c2898c5a58102cea3 \
  --dataset search-v2 --split dev \
  --sample-repeats 0,1,2,3,4,5 --compare-repeats 1,3 \
  --out archived-noise.json
```

| Repeats per side | A/A trials | Mean task flip rate | Mean absolute delta | False constraint rejection rate |
|---:|---:|---:|---:|---:|
| 1 | 3 | 3.10% | 0.77 pp | 100% |
| 3 | 1 | 4.65% | 0.00 pp | 0% |

Three repeats reduce the aggregate delta in this small archived sample. One A/A
trial at three repeats is not enough to set a repeat policy. Run a fresh calibrated
study before changing the current count.

## Controlled repeat-count fixture

`calibrate_sample_pool` also evaluates repeat counts from complete archived samples
or a controlled scripted fixture. It groups adjacent task passes into independent A/A
trials. No task pass is reused within one repeat-count result. It rejects a pool that
cannot supply both sides of one trial.

The test fixture in `tests/test_noise.py` has twenty task records. A task succeeds in
sample positions 0, 2, 3 and 4 of every six. Its results are measured through the same
paired-report code as production, and deliberately describe only the fixture:

| Repeats per side | A/A trials | Mean task flip rate | Mean absolute delta |
|---:|---:|---:|---:|
| 1 | 6 | 66.7% | 66.7 pp |
| 3 | 2 | 0.0% | 0.0 pp |

This verifies the mechanics of averaging repeats. It does not estimate a provider's
noise level.

## Sensitivity to the split of archived passes

Add `--six-pass-audit` to the command above and repeat with `--split selection`.
All 20 ordered ways of splitting the same six passes into two sets of three were
evaluated with the current gate. Each row describes a single archived six-pass
pool. The 20 partitions overlap and cannot be treated as independent trials.

| Split | Tasks | Tasks with mixed success | Constraint rejections | Recorded API-equivalent USD for six passes |
|---|---:|---:|---:|---:|
| DEV | 172 | 9 | 1/20 | 0.316897 |
| SELECTION | 129 | 2 | 0/20 | 0.235501 |

The DEV rejection came from one critical task with passes 1, 2 and 4 as the
baseline. These are retrospective measurements with the current gate. They
do not establish an improvement over the historical result under earlier
settings. The current harness matches the archived SHA. Ten distinct passes
per split are needed for even one five-versus-five trial. Keep the existing
repeat policy and leave issue 6 open pending stronger evidence.
