# P14.2c · Offline search with measured executions

On 2026-12-16, HEL Hybrid retained all 30 full HEL incumbent hashes
while avoiding 2,700 of 9,360 DEV executions. GEAR GEPA avoided 4,014.
Both reached 44/50 in every G5 trial. Random Search averaged 41.4/50.
These results cover the known P14.2b fixtures only. No live API calls,
release evaluation or promotion occurred.

## Trajectories

Cells show mean challenge success, mean DEV success and total DEV calls
across five seeds. G0 includes the baseline. Each generation also incurred
250 challenge calls per arm after locking the entire experiment.

| Generation | HEL | HEL Hybrid | GEAR GEPA | Random Search |
|---|---:|---:|---:|---:|
| G0 | 80% / 58.12% / 585 | 80% / 58.12% / 585 | 80% / 58.12% / 585 | 80% / 58.12% / 585 |
| G1 | 86% / 80.34% / 1755 | 86% / 80.34% / 1215 | 86% / 80.34% / 915 | 80.4% / 58.80% / 1755 |
| G2 | 86% / 88.03% / 1755 | 86% / 88.03% / 1215 | 86% / 88.03% / 910 | 81.6% / 64.79% / 1755 |
| G3 | 88% / 89.74% / 1755 | 88% / 89.74% / 1215 | 86.4% / 88.38% / 966 | 82% / 66.67% / 1755 |
| G4 | 88% / 89.74% / 1755 | 88% / 89.74% / 1215 | 88% / 89.74% / 1000 | 82% / 68.21% / 1755 |
| G5 | 88% / 90.09% / 1755 | 88% / 90.09% / 1215 | 88% / 90.09% / 970 | 82.8% / 68.72% / 1755 |

The 30,726 measured DEV calls saved 6,714 (17.93%) against four full
allocations of 9,360. Including 6,000 validation calls yields 36,726
versus 43,440 (15.46% saved). Savings are relative to the full design.
The two full controls each used exactly 9,360 calls.

## Checks

All 90 shared incumbent hashes matched P14.2b by arm, seed and generation.
At G5 GEAR and HEL produced different rankings in 9 of 250 paired
observations with identical pass decisions. At G3 the corresponding counts
were 68 different rankings and four different decisions. The five seeds
reuse the same 50 questions. Equal scores cannot establish equivalence on
new tasks. GEAR reached 88% one generation later, using 4,376 cumulative
DEV calls through G4 versus Hybrid's 4,230 through G3. This retrospective
comparison does not change the predefined G5 endpoint.

See [protocol](method.md), [implementation hashes](protocol.json),
[locked choices](locked.json), [trial counters](trials.json),
[per-generation results](results.csv) and [paired statistics](summary.json).
Use the P14.2b GEAR checkout and a new output directory on macOS.

```sh
out=artifacts/studies/p14c-replication
.venv/bin/python -Bm scripts.run_p14c --gear "$P14_GEAR_ROOT" --out "$out" \
  --run-sha e5a6257688a7c776283f4ae2e8bb7819f848565904bd48f58b0ea483034cc690
.venv/bin/python -Bm scripts.audit_p14c "$out"
.venv/bin/python -Bm scripts.render_p14c "$out"
```

## Testing the workers on a new revision

The archived study pins its parent protocol and source files. A changed checkout
or Python version can invalidate those pins. Do not edit the historical
digests to authorize a new run. On macOS, point `P14_GEAR_ROOT` at a local
checkout of GEAR revision `8759626a91fbaf8955696489fff9e57427032d6a` and run

```bash
python -m pytest -q tests/test_p14_runner.py tests/test_run_p14c.py
```

These synthetic tests exercise pinned upstream workers and task accounting.
They neither authorize nor reproduce the original comparative study.
