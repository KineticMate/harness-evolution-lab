# Historical model costs and quality · P10.2

Decision on 2026-12-16 — **ABSTAIN**. These two historical comparisons were
exploratory. They lack a prospective non-inferiority protocol, A/A noise clearance
and a calibrated business profile. Never use these outcomes as labels for DEV.
The independent prospective matrix has to be frozen before new observations.

## Reproduce

The private pilot archive must already be present. No provider or API key is
required. Public tests use synthetic records. The CLI writes aggregates to a
new file outside the source archive.

```bash
.venv/bin/pytest -q tests/test_model_archive.py tests/test_payment_replies_study.py
workspace=$(mktemp -d)
.venv/bin/python scripts/audit_model_archive.py \
  --root artifacts/pilots/claude-10-20261216 --out "$workspace/replay.json"
```

The two pinned plans identify 20 search families with three repeats and 18
orders families with one run each. For search, replay the action scorer on
the archived output. For orders, use the [separate v1 audit](p7-p8-offline.md)
for actions and payment evidence. Coverage is definite v1 verdicts out of all
order replies. A conflict is a review signal. All three are on the same task.

| Domain | Model 5.5 | Harness | Actions passed | Replies covered | Conflicts | Tokens in / out | Model p95 ms | Estimated USD |
|---|---|---|---:|---:|---:|---:|---:|---:|
| Search | Haiku | Base | 48/60 | — | — | 106445 / 14368 | 3664.90 | 0.0178285 |
| Search | Haiku | G4 | 60/60 | — | — | 132760 / 16067 | 3412.30 | 0.0213095 |
| Search | Sonnet | Base | 48/60 | — | — | 102940 / 10223 | 6763.95 | 0.3081100 |
| Search | Sonnet | G4 | 60/60 | — | — | 125217 / 12352 | 7270.15 | 0.3739540 |
| Orders | Haiku | Base | 18/18 | 4/18 | 1 | 68119 / 7142 | 4706.80 | 0.0103829 |
| Orders | Haiku | B | 18/18 | 3/18 | 1 | 74203 / 7297 | 3900.75 | 0.0110688 |
| Orders | Sonnet | Base | 18/18 | 4/18 | 0 | 67260 / 5436 | 6339.30 | 0.1888800 |
| Orders | Sonnet | B | 18/18 | 4/18 | 1 | 72630 / 5188 | 6402.30 | 0.1971400 |

Model duration sums recorded wall times per run and uses interpolated percentiles.
It excludes local tools, orchestration and queueing outside those requests.
The pilot disabled SDK retries and rejected billed cache usage. The replay rejects
unrecognized prices, extra usage fields, incomplete blocks, unrecorded or
censored runs, nonzero local tool fees and duplicate or missing request IDs.
The 688 comparison receipts match the 312 runs by stage, model and multiset of
input/output token pairs. The cassettes lack provider request IDs. This limits
the precision of attribution. Local compute and human time were unmetered.

## Historical ledger

All 46,605 recorded requests were priced from returned token counts using the
pilot rates. The resulting USD estimate is independent of invoice adjustments,
tax and discounts. Both original comparison starting balances reconcile.

| Scope | USD |
|---|---:|
| Earlier baselines | 1.5276497 |
| Optimization proposal generation | 1.1989680 |
| Optimization evaluation | 5.9170480 |
| Search comparison execution | 0.7212020 |
| Orders comparison execution | 0.4074717 |
| **Historical total** | **9.7723394** |

One-time optimization spans several experiments, including later generations.
There is no defensible assignment of the entire budget to G4. Recurring
comparison cost includes model execution only. The comparison scripts made
no separate paid evaluator, proposer or orchestration requests. Replaying
the archive offline incurred zero new provider cost.
