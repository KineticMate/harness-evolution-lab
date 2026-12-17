# P6 validation record, 2026-12-16

## Decision

Keep full evaluation as the default. The best deterministic patch enables
negation filtering. Its SHA `c06a580c1c3f` already matches the checked-out
search-agent. This independently validates a gain over the pinned v0.1.0
fixture `07d47179808f`. It provides no further uplift over the current harness.
No promotion, deployment or publication took place.

## Reproduction and uncertainty

Run the [frozen study](p6-search-v2-protocol.md) in a fresh directory, then
`python scripts/verify_p6_nominee.py <study-directory>` from the checkout.
The second command checks the preregistration digest, gate, split, run matrix
and winner, then checks all public tasks. Never regenerate sealed data to
reproduce these results. The operator ran one separate release check for the
nominated pair under the P6.3 request. The study's own report ends before
that step.

The frozen protocol SHA was
`c34dca5d60c4236e54d616fa33ca60737a9548d37f00632975b6513808bab798`.
The four strategies used four seeds each, with 504 candidate-task evaluations
on DEV per run. Full, predicted and staged selected the same patch four times
each. Random selected it three times and returned NO_CHANGE on seed 41. The
seeds reuse the same tasks and deterministic proposals. Repeated wins are
correlated. Some strategies generate more proposals, and SELECTION use varies.
The matched DEV budget does not equalize the whole search cost.

Across all 16 isolated searches, the stores contained 16,686 task executions
and 16,686 fixture calls, totaling 17,995.34 simulated units. This includes
baseline and selection work. There were zero model calls and zero execution
errors. This count excludes the subsequent full DEV recheck and release check.

| Split | Tasks | Success delta | Family bootstrap 95% CI |
|---|---:|---:|---:|
| Full DEV | 172 | +15.70 pp | +7.51 to +25.15 |
| SELECTION | 129 | +13.95 pp | +4.65 to +25.58 |
| Sealed | 87 | +13.79 pp | +3.45 to +27.59 |

The sealed runner recorded `rel_83ad0c5796cb` as RELEASE_READY. Across 29
families, success went from 40.23% to 54.02%, with 12 wins, 75 ties, zero
losses, hard failures or critical regressions. Cost was 0.9968× and p95
latency 1.00×. The ledger advanced from 1/5 to 2/5. Another, model-backed
pair had previously used the same split. This is a public synthetic benchmark
with family separation and limited queries. The confidence interval covers
task-family variation. It cannot establish performance on new production data.

## Model-backed controls

Use the local archive only when the original harness snapshots and raw samples
are present. The command refuses incomplete data.

```sh
python scripts/paired_validation.py --baseline 3efadd55 --candidate d51fdd6e \
  --archive --split selection --out artifacts/studies/archive-recheck
```

The retrospective search-v2 SELECTION comparison held model and effort fixed.
Three repeats per arm yielded 75.19% to 94.57%, +19.38 pp (95% CI +7.23 to
+32.30), cost 1.1288× and p95 latency 0.9907×. The 774 recorded samples sum
to 0.251502 usage units. This excludes historical proposal and search costs.
The matching DEV archive is incomplete. See [A/A calibration](noise-calibration.md).
Older orders-v2 tier reports used different fixtures and held effort low.
They cannot isolate the effect of effort here.

For a new study, omit `--archive`, choose a fresh output directory and pass
a positive `--budget-usd`. This writes a plan only. The DEV preflight requires
2,580 executions (five repeats each for baseline, candidate and a disjoint
A/A control). A live run requires an approved cap and the same arguments with
`--approve-plan <sha>` and another new output directory. Any change to scope,
price table, gate, inputs or budget invalidates the digest. The ledger covers
all three arms, including retries. Incomplete runs yield no comparison.
Single-factor comparisons reject mixed model, effort and harness changes.
The current adapter prices one model. Another model needs a reviewed price
entry before a bounded experiment. No new paid study was authorized or run.

## Publication preflight

Run `python scripts/publication_review.py` from the checkout. It checks tracked
and nonignored untracked files for sensitive paths and selected credential
patterns, including decompressed gzip data, without printing matches. It also
checks provenance markers. Keep the root Apache-2.0 license, the pinned
[Harbor source record](../../tests/fixtures/harbor-hello-hitch-v0.2.19/SOURCE.md)
and [tau-bench MIT notices](../../hel/adapters/tau_retail/data/SOURCE.md).
Gear-inspired comparison scripts use local code. Keep runtime stores,
credentials, customer traces, provider responses and private release evidence
outside public exports. This review covers the working tree only. Before
publishing, separately review the actual export, history, image assets and
permissions. No public release is authorized by these checks.
