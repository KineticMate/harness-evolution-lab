# P10 offline model matrix and decision contract

This document defines an offline, provider-independent comparison plan. It does
not execute a provider call, inspect pilot data, or claim a measured winner.

## Frozen 2 by 2 matrix

`hel.studies.model_matrix.freeze_matrix` accepts exactly two model cards and two
harness specifications. Every card × harness cell is planned for every task
family and repeat. A seeded schedule randomizes both block order and the model
order within each paired block. A paired block keeps its family, repeat and
harness fixed, so the model is the only changing factor.

All compared harnesses must declare the identical prompt revision. The planner
rejects duplicate IDs, missing prices, invalid context limits, incompatible tool
support, empty/duplicated task families, invalid repeats, and prompt changes.
`validate_completed_cells` rejects a receipt set with a missing, duplicate, or
unplanned model × harness cell. `validate_completed_runs` applies the same
check to every model × harness × family × repeat execution cell.

The included archived model cards use the rates supplied on 2026-12-16:

| Model | Input USD / million tokens | Output USD / million tokens |
|---|---:|---:|
| `claude-haiku-5-5` | 0.10 | 0.50 |
| `claude-sonnet-5-5` | 2.00 | 10.00 |

Provider model ID, effort, context limit, tool support, cache terms, pricing
date and synthetic-field markers live in each card. Only the two rates and date
are archived inputs here. `synthetic-standard` effort, 200,000 context tokens,
tool support, and a cache-disabled cache term are explicitly synthetic planning
parameters. They must be replaced with dated provider evidence before a live
study or a billing claim.

## Decision engine

`hel.studies.model_decision.recommend` consumes normalized future-study
evidence. The caller predeclares the non-inferiority margin, minimum coverage,
maximum p95, maximum safety failures and minimum independent family count.
For each configuration it records a quality score, cost/request, coverage,
p95, safety results, calibration status, one-time cost and candidate-minus-
baseline family deltas.

The engine requires every configuration to use exactly the baseline's family
set and checks that its quality score equals baseline quality plus the mean
paired delta. It reports a seeded paired-family bootstrap 95% interval for
each configuration. It rejects missing/non-finite costs or latency, invalid
quality/coverage, unsafe rows, zero safety observations, uncalibrated rows,
underpowered evidence and a lower quality interval below the margin. It exposes
a rule-of-three upper bound only when zero safety failures were observed; a
nonzero observed failure has no fabricated upper-bound estimate.

Among eligible configurations it reports the quality/cost Pareto frontier and
selects the unique least-cost configuration. It abstains for an ineligible
baseline, no eligible configuration, or an eligible cost tie. Break-even
requests use `ceil(max(0, incremental one-time cost) / recurring savings)`;
they are absent when there is no recurring saving.

## Reproduction

```bash
.venv/bin/pytest -q tests/test_model_matrix.py
.venv/bin/ruff check hel/studies/model_matrix.py hel/studies/model_decision.py tests/test_model_matrix.py
.venv/bin/mypy hel
```

## Limitations

This is a protocol and eligibility engine, not P10.2 receipts or a live model
study. It has no provider confirmation of synthetic fields, no actual cache,
retry, tool, orchestration or evaluation charges, and no archived quality,
safety, latency or calibration evidence. A recommendation produced from future
normalized input remains a separate human sign-off from deployment.
