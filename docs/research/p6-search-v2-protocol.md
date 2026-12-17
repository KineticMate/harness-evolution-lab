# P6 search-v2 offline protocol

The executable protocol is [`hel/studies/p6_search_v2.py`](../../hel/studies/p6_search_v2.py).
It is written to `preregistration.json` before any task runs. The script refuses to
reuse an output directory.

It evaluates the deterministic search fixture from
`tests/fixtures/search-agent-v0.1.0` on a frozen public search-v2 DEV subset of 168
task IDs. Every strategy and seed has one round and exactly 504 logical DEV
candidate-task evaluations:

| Strategy | Candidate pool | Finalists | Staging | DEV evaluations |
|---|---:|---:|---|---:|
| full | 3 | 3 | full DEV | 504 |
| predicted | 5 | 3 | predicted top three | 504 |
| random | 5 | 3 | seeded hash order | 504 |
| staged | 5 | 2 | 33-task local, 102-task bridge | 504 |

The study freezes seeds 11, 23, 37 and 41. It records full SELECTION gate decisions,
per-winner paired family-bootstrap 95% intervals, critical regressions, losses and
isolated `run.json` cost evidence. It stops after one round even when a winner exists.
No live provider call is possible with this adapter.

Run it only from a clean new output directory:

```bash
.venv/bin/python scripts/run_p6_search_v2_study.py \
  --out artifacts/studies/p6-search-v2-offline-20261216
```

The sealed dataset is not loaded, reset or copied. The report can nominate one
SELECTION-eligible winner, ranking selection uplift, then cost multiplier, then SHA.
It does not run P6.3. A human must approve one existing `hel release check` separately.
