# P8.3 matched replay

This study compares shortlist policies on the same frozen, deterministic HEL
rounds. It is an extension of the earlier [matched screening study](gear/matched.md).
It is not a comparison with upstream Gear, a live-provider experiment, or a claim
about API savings.

## Protocol

The runner first creates the full deterministic reference trajectory on `search-v1`
and `orders-v1`. It records the candidate pool, champion, task identities and
original independent SELECTION verdicts. It then replays DEV gains with 100 seeds.
Each policy receives exactly three complete DEV passes in each round. The report
consults the saved SELECTION verdict only after a shortlist is fixed.

The reference trajectory pins `OperatorPlan(rank="source")`, checks every
historical candidate pool in source order by proposal ID and harness SHA, and
checks a digest of every replay row. Thus “First three” remains the first three
proposed candidates even if a future default recipe changes.

Candidate-task pairs are a logical work measure. They include cached reuse and
exclude the baseline, proposal generation, held-out checks and infrastructure. The
fixtures make no model calls. Therefore they are neither dollars nor a prediction
of savings for a live provider.

```bash
study_base=$(mktemp -d)
.venv/bin/python scripts/matched_screening.py "$study_base/study"
```

The script requires a new output directory. It writes one JSON file per domain and
`summary.json`, including checksums, policy outcomes and a manifest digest.

## Offline result

Run on 2026-12-16 with the committed deterministic fixtures. There are five frozen
rounds in each seed. Three rounds have a reference winner and two result in
`NO_CHANGE`. The seeds reuse those rounds, so the 300 winner observations are
correlated replays, not independent experiments.

| Policy | Reference winners retained | Recall | Eligible proposals lost | Extra `NO_CHANGE` | DEV pairs | SELECTION pairs | Total logical pairs | SELECTION task losses | Critical regressions |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| First three | 200 / 300 | 66.7% | 100 | 0 | 164,700 | 99,000 | 263,700 | 0 | 0 |
| Predicted top three | 300 / 300 | 100.0% | 0 | 0 | 164,700 | 99,000 | 263,700 | 0 | 0 |
| Seeded random three | 191 / 300 | 63.7% | 152 | 72 | 164,700 | 88,425 | 253,125 | 0 | 0 |
| Staged | 299 / 300 | 99.7% | 1 | 0 | 164,700 | 85,200 | 249,900 | 0 | 0 |

First three misses the source-order-fourth winner in `orders` round one on every
seed, but another eligible finalist still wins, so it creates no extra `NO_CHANGE`.
Staged spent the same DEV allocation as every matched arm and used 5.2% fewer total
logical pairs than predicted. The difference comes from fewer finalists reaching
SELECTION. Its only missed reference winner was `orders` round one at seed 7. It
selected a different eligible candidate. No selected change lost a SELECTION task
or introduced a critical regression in this replay.

The unrestricted reference uses 2,313 candidate DEV pairs across its full trajectory.
It is intentionally outside this equal-budget comparison. The report also preserves
NO_CHANGE decisions. A policy cannot select a proposal excluded during DEV screening.

## Decision

Keep full evaluation as the default. `staged-v1` is available as an opt-in named
recipe for deterministic adapters. It has not been validated on independent live
trajectories, stochastic agents or external benchmarks. P8.3 provides a reproducible
screening result. It does not establish parity with any named upstream algorithm.
