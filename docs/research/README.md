# Research records

The `p6` to `p25` prefixes are the build phases in which each record was written. Start with the studies that the main README reports. The phase records are the audit trail behind them.

## Studies in the README

| Study | Record |
|:--|:--|
| Orders v1 and v2 on live Claude models | [aggregates.json](orders/aggregates.json), [ADR-0014](../adr/0014-held-out-situations.md), [ADR-0015](../adr/0015-model-tier-study.md) |
| Frozen tool-calling policy on BFCL v4 | [bfcl/README.md](bfcl/README.md) |
| Multi-item search on WANDS, including the matched control | [Results](wands-intents/README.md), [paired counts](wands-intents/paired.csv), [verification](wands-intents/verify.py) |
| HEL, Hybrid, GEAR GEPA and Random Search | [p14c/README.md](p14c/README.md) |
| HEL and DSPy GEPA on a single-turn tau-bench Retail variant | [p48-tau-bench-sota.md](p48-tau-bench-sota.md), [p49-coupled-minibatch-tau.md](p49-coupled-minibatch-tau.md) |
| Live evolution against a fixed repair on dbt models | [p47-roadmap-live-evolution.md](p47-roadmap-live-evolution.md) |
| Offline helpdesk replay | [p23/README.md](p23/README.md) |

## Product search experiments

The search series has its own phase numbers. The [first comparison](product-search/README.md)
tested four strategies on fresh queries. The subsequent studies cover
[filter repair](product-repair/README.md), [retrieval](product-retrieval/README.md)
and [query families](product-families/README.md). The [external transfer study](product-external/README.md)
froze the policies before scoring WANDS and Diginetica. The next two studies
allowed adaptation on WANDS and measured [discovery of split queries](wands-discovery/README.md)
and [transfer to new wording](wands-intents/README.md).

## Evaluation method

| Topic | Record |
|:--|:--|
| Noise in stochastic adapters | [noise-calibration.md](noise-calibration.md) |
| Preregistration for the HEL and GEAR comparison | [p14-preregistration.md](p14-preregistration.md) |
| HEL and GEAR parity, then independent search | [p14-parity](p14-parity/README.md), [p14b](p14b/README.md), [gear](gear/README.md) |
| Search-v2 protocol and validation | [p6-search-v2-protocol.md](p6-search-v2-protocol.md), [p6-validation.md](p6-validation.md) |
| Orders v3 regression scenarios | [orders-v3-regression-scenarios.md](orders-v3-regression-scenarios.md) |

## Phase records

| Phase | Subject | Records |
|:--|:--|:--|
| P7 | Payment reply calibration | [p7-calibration.md](p7-calibration.md), [p7-p8-offline.md](p7-p8-offline.md), [p7-v3.md](p7-v3.md) |
| P8 | Matched replay and bounded evolution operators | [p8-matched.md](p8-matched.md), [p8-operators.md](p8-operators.md) |
| P9 | Isolated tool change in Docker | [p9-runner.md](p9-runner.md), [p9-trial.md](p9-trial.md) |
| P10 | Model matrix, costs and prospective review | [p10-matrix.md](p10-matrix.md), [p10-archive.md](p10-archive.md), [p10-review.md](p10-review.md) |
| P11 | Constrained routing and shadow comparison | [p11-routing.md](p11-routing.md), [p11-shadow.md](p11-shadow.md), [p11-archive.md](p11-archive.md) |
| P12 | Challenge candidates, public replay and freeze controls | [p12-challenges.md](p12-challenges.md), [p12-replay.md](p12-replay.md), [p12-review.md](p12-review.md) |
| P13 | Python SDK surface | [p13-sdk.md](p13-sdk.md) |
| P25 | Restricted Codex runner | [p25-codex-runner.md](p25-codex-runner.md) |
| P37.3 | Unseen WDC `100un` product identity matching (5-arm study + dependence audit) | [p37-unseen-100un.md](p37-unseen-100un.md), [summary.json](p37-unseen/summary.json) |
| P39 | Isolated DuckDB + `dbt-duckdb` SQL repair pilot (12 families) | [p39-dbt-duckdb.md](p39-dbt-duckdb.md), [summary.json](p39-dbt-duckdb/summary.json) |
| P44-live | Live-model `PydanticAIHelpdeskAdapter` 4-arm evaluation | [p44-pydantic-ai-live.md](p44-pydantic-ai-live.md), [summary.json](p44-live/summary.json) |
| P47 | `ROADMAP.md` 3-arm live evolution vs a fixed repair on 30-family DuckDB+`dbt` | [p47-roadmap-live-evolution.md](p47-roadmap-live-evolution.md), [summary.json](p47-roadmap/summary.json) |
| P48 | Baseline, fixed repair, DSPy GEPA and HEL on a single-turn `τ-bench Retail` variant | [p48-tau-bench-sota.md](p48-tau-bench-sota.md), [summary.json](p48-tau-bench-sota/summary.json) |
| P49.1 | Naive (uncoupled) minibatch screening negative result on `τ-bench Retail` | [p49-minibatch-tau.md](p49-minibatch-tau.md), [summary.json](p49-minibatch-tau/summary.json) |
| P49.2 | Coupled minibatch reflection fix + live `τ-bench Retail` verification (`19/62`, 300 calls) | [p49-coupled-minibatch-tau.md](p49-coupled-minibatch-tau.md), [summary.json](p49-coupled-minibatch/summary.json) |
| P50 | NavSkill-inspired DEV-only `ResearchNotebook` A/B test on `τ-bench Retail` (`18/62`, winning policy truncated) | [p50-navskill-notebook-tau.md](p50-navskill-notebook-tau.md), [summary.json](p50-navskill-notebook/summary.json) |

The JSON files next to these records hold the archived inputs and outputs that the records cite.
