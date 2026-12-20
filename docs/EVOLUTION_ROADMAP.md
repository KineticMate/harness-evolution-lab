# Harness Evolution Lab — evolution roadmap

> Historical development plan. See the [current roadmap](../ROADMAP.md) for next steps.

Approved direction, 2026-12-16. These P0–P6 identifiers refer to the second development
cycle. The original implementation phases in the master spec remain historical.
Goal: find better declarative harnesses under a fixed evaluation budget and show
whether improvements survive independent review. Training weights and arbitrary
executable edits are outside this cycle. See [the offline pilot](research/gear/README.md).

Start with P0 → P1 → P2. P3 can start after P1. P4 uses P3. P5 can show local
artifacts after P1 and integrate P2–P4 as available. P6 requires P2–P5. Effort
ranges are planning estimates in engineering days, excluding live model costs.
Keep full evaluation as the reference. All finalists still face the entire DEV
check, paired SELECTION, sealed release process and human approval. A valid
experiment can end in NO_CHANGE.

Local status, 2026-12-16. Checks indicate local implementation and offline verification.
No remote code delivery yet. See the [pilot results](research/gear/pilot.md),
[matched comparison](research/gear/matched.md), [budget and experience decision](adr/0016-invocation-budgets-and-experience.md)
and [A/A measurement](research/noise-calibration.md). Issue 6 remains open for
the five-repeat study. P2.4 covers the tooling and archived calibration only.

The [adapter suite](adapter-contract.md) includes one [Harbor case](harbor/hello-hitch.md).
The [orders-v3 benchmark](research/orders-v3-regression-scenarios.md) exposed
a duplicate-charge problem. Its proposed fix tied on SELECTION. The
[P6 study](research/p6-validation.md) reproduced the existing search harness
and passed one sealed check against v0.1.0. P6.2 remains open for approved
live trials. Keep full evaluation as the default.

## P0 — Make experiments reproducible (1–2 days)

- [x] P0.1 Reproduce the two versus five candidate collision. Separate the stable
  configuration digest from the identity of each execution. Include champion,
  datasets, proposer, gate, history, strategy, seed and limits. Link summary to rounds.
- [x] P0.2 Keep old artifacts readable. Ensure a budget stop after a winning round
  preserves that winner. Save the stop reason and test interrupted versus completed runs.
- [x] P0.3 Declare Claude Agent SDK dependencies. Verify clean dev installation,
  type checking, tests and offline demo with isolated artifacts and sealed directory.

Exit: repeat a configuration and change count, gate and seed in one store. All reports
remain readable, only equal configurations share a digest, and no existing data is migrated.

## P1 — Compare search policies (4–7 days)

- [x] P1.1 Separate proposal generation from screening. Validate edits first.
  Implement full, predicted top-k and seeded random controls behind CLI and Python.
  Log excluded proposals separately from measured failures. Keep full as default.
- [x] P1.2 Implement GEPA-inspired nested DEV screening. Sample failures and controls
  across families, retain a configurable cohort at each step, reuse matched outcomes
  and fall back to full DEV on small samples. Record stage scores and evaluation counts.
- [x] P1.3 Add an OPRO-style prompt proposer using scored DEV history and a bounded
  context. Test with recorded responses. Refuse policy or scorer edits outside the manifest.
- [x] P1.4 Run a matched-budget comparison on search and orders. Freeze seeds, pools
  and task sets. Report candidate-task evaluations, finalists lost, selected SHA,
  NO_CHANGE and regressions. Extend the read-only dashboard to show the audit trail.

Exit: reproduce full demo winners, demonstrate deterministic replay of choices and
show that excluded candidates cannot win. Keep experimental policies opt-in until P6.

## P2 — Budget and experience (4–7 days)

- [x] P2.1 Ledger per invocation for proposer, executor, critic, retries and repeats.
  Separate cached evaluations, estimated API-equivalent spend and actual billed spend.
- [x] P2.2 Reserve budget before operations. Stop or abstain when the remaining amount
  cannot fund a valid comparison. Simulate failures, concurrency and partial completions.
- [x] P2.3 Scope memory by dataset version, adapter and configuration. Store predictions,
  observed DEV deltas and mechanisms. Audit resume for leakage and stale decisions.
- [x] P2.4 Calibrate noise and repeat counts with identical-harness controls (issue 6).

Exit: fake-provider tests show no overspend under the declared cost bounds, a complete
ledger and no held-out cases in experience. Document uncertainty and fallback behavior.

## P3 — External benchmarks and adapters (5–10 days)

- [x] P3.1 Publish a minimal adapter contract and conformance suite for traces,
  cost, repeatability, tool permissions and unsupported replay modes.
- [x] P3.2 Import one pinned Harbor task pack, isolate its execution and verify
  fixture hashes, license, timeouts, resource caps and scorer ownership.
- [x] P3.3 Exercise a second runtime against the same task contract. Document how
  single-turn tau retail differs from published interactive scores.

Exit: two runtimes produce comparable reports on identical fixtures. Unsupported
capabilities fail explicitly. No network or paid integrations are required in CI.

## P4 — Generate regression scenarios (4–7 days)

- [x] P4.1 Address orders split leakage and weak scoring (issue 17). Hold out whole
  request types and separate phrasing templates. Version the new benchmark.
- [x] P4.2 Derive DEV-only scenarios from failure traces. Vary retries, stale reads,
  concurrent writes and partial refunds. Preserve checkpoints and expected state.
- [x] P4.3 Deduplicate by family and test scorers with deliberately broken agents.
  Require independent review before promoting generated fixtures into a benchmark.

Exit: replay each generated case from a seed, detect duplicate refunds and unintended
writes, and prove no generated examples entered the current evaluation splits.

## P5 — Experiment dashboard (7–12 days)

- [x] P5.1 Fix round links and tile counts (issue 19). Index legacy and new reports
  without reading sealed examples. Show missing evidence explicitly.
- [x] P5.2 Build a lineage view with diffs, trace replay, screening reasons,
  per-category regressions, confidence intervals and cost/quality comparisons.
- [x] P5.3 Connect review status, shadow metrics and rollback evidence (issues 8, 18).
  Keep approval separate from visualization. Verify keyboard and mobile navigation.

Exit: follow a failure through a rejected and a winning proposal to release evidence.
Test empty, partial, legacy and large stores. Redact model and customer data.

Verification: the legacy store indexed 36,843 public runs, 170 experiments,
31 rounds and six releases with no schema errors. The search and orders-v3
dashboards contained 297 HTML pages and 4,363 internal links including anchors.
All targets resolved. With Playwright and Chromium installed, run
`python scripts/check_dashboard_browser.py <populated-site-directory>`.
The check exercised 15 views per store at 360 and 1280 pixels, first-focus
skip navigation, lineage and Escape in filters. Keep these snapshots local.

## P6 — Independent validation and publication (5–10 days)

- [x] P6.1 Freeze datasets, primary metric, matched budgets, sample sizes, stopping
  rules and the minimum effect before comparing policies. Reserve independent families.
- [ ] P6.2 Run offline controls, then approved live comparisons with noise estimates.
  Separate effects of harness, model and reasoning effort. Include full search cost.
- [x] P6.3 Check the chosen finalist once on independent holdout. Document uncertainty,
  negative results and reproducibility. Review rights and secrets before public release.

Exit: recommend a new default only with independent evidence, acceptable costs and
no gate violations. Otherwise retain full evaluation. Publication is a separate decision.
