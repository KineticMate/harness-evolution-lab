# HEL development plan · P7–P14

> Historical development plan. See the [current roadmap](../ROADMAP.md) for next steps.

[Previous cycle](EVOLUTION_ROADMAP.md)

The goal is to select the lowest-cost agent configuration that meets declared task, business and safety requirements. A tie, insufficient evidence or NO_CHANGE is a valid result. This cycle extends the P0–P6 roadmap. P6.2 and noise calibration remain prerequisites for claims about live gains.

## Local progress

Checked items describe local evidence. The [first offline record](research/p7-p8-offline.md) covers the historical audit and recipe integration.

| Stage | Local handoff on 2026-12-16 | Remaining boundary |
|---|---|---|
| P7 | [V3 regression](research/p7-v3.md) — 288/288 reviewed DEV labels matched | Original v2 coverage failed. Fresh calibration still required. |
| P8 | [Operators](research/p8-operators.md) and [matched replay](research/p8-matched.md) — 2,000 historical rows reproduced | Full remains the default. No live savings claim. |
| P9 | [Limited GO](adr/0017-tool-sandbox-static-admission.md) and [Docker trial](research/p9-trial.md) | Both patches rolled back. No general executor or deployment. |
| P10 | [Matrix](research/p10-matrix.md), [paired review](research/p10-review.md), [archive](research/p10-archive.md) and [accepted ABSTAIN](research/p10-archive-signoff.json) | Existing configuration retained. No deployment. |
| P11 | [Routing and handoffs](research/p11-routing.md) | [Paired archive](research/p11-archive.md) and [DEV fallback](research/p11-shadow.md). NO_CHANGE. No live routing. |
| P12 | [Reviewed DEV freeze](research/p12-review.md) — 288 cases across 144 pairs, six templates | Three public reservations. No sealed publication or promotion. |
| P13 | [SDK and clean wheel](research/p13-sdk.md) | Offline consumer smoke test passed. No public release. |
| P14 | [Offline preregistration](research/p14-preregistration.md) and [shared evaluator](../hel/studies/gear_evaluator.py) | [Offline parity](research/p14-parity/README.md) passed for 468/468 pairs. NO_WINNER. [Independent offline search](research/p14b/README.md) complete. Live study pending. |

## Dependencies

| Stage | Start when | Handoff |
|---|---|---|
| P7 | Immediately | Independent action and reply evidence for P10 and P12 |
| P8 | Immediately | Named and auditable recipes for P9, P13 and P14 |
| P9 | P8.1 | Reviewed isolation before any executable mutation |
| P10 | P7.1, then P7.2 for replay and P7.3 for recommendation | Frozen model matrix for P11 and P14 |
| P11 | P10.3 and P12.2 | Reversible shadow-only policy |
| P12 | P7.1 | Fresh reviewed families for P14 |
| P13 | P8.2 | Packaged adapters for the comparison runner |
| P14 | Protocol now, runner after P8.3, P10.2, P12.3 and P13.2 | Live study additionally requires P7.3, P10.3, noise calibration and explicit approval |

## Sequence and operating rules

- Wave 1. Start P7 and P8 in parallel. Freeze the P14.1 protocol before running comparative experiments. First evidence comes from historical replay and deterministic tests.
- Wave 2. Use the contracts to build P9 isolation, P10 model comparison and P12 challenge sets in parallel. P13.1 can start once P7/P8 interfaces stabilize.
- Wave 3. Combine P10 and P12 in P11, exercise the SDK in P13, then run P14.2–3. P9 and P11 are separate optional tracks for P14. Keep them out of the matched declarative comparison.
- Estimates are engineering days per stage, not API budgets. Work offline by default. A live study needs its own approved spend ceiling, separate stores, a cost ledger including retries and failed attempts, and a noise check. Never spend the remaining pilot balance automatically.
- Record configuration, versions, seed, input hashes, evidence and stopping reason. Keep DEV feedback separate from SELECTION and sealed evaluation. Freeze primary metrics before testing. Keep full evaluation as default. No automatic release, no private task text in Issues and no weakening current gates.
- For each task supply tests, a reproduction command and a result or explicit limitation. Review release evidence independently of code delivery. Roll back opt-in paths by disabling them and preserve old artifacts.

## P7 — Evaluate business correctness of customer replies (5–8 days)

Separate correct state changes from correct explanations. In the orders pilot, two captures of 50 on a 100 order produced conflicting claims while the state checks passed. Equal amounts alone do not prove a duplicate or justify a refund.

### P7.1 — Define an evidence-based payment reply evaluator
- [x] Extract relevant captured totals for one order. Ignore other orders, failed and refunded payments. Treat missing evidence or ambiguous claims as unknown.
- [x] Check Polish statements about duplicate charges, split payments and proposed refunds against available evidence. Separate supported, contradicted and review-needed outcomes. Keep explanations as reason codes.
- [x] Test 50 + 50 against 100, a real excess, negation, mixed statuses and absent replies. A correct no-write action must not mask an unsupported claim.

### P7.2 — Audit archived orders without changing the historical scores
- [x] Join versioned task definitions with the four configuration archives by task and run. Reject incomplete or duplicate samples and mismatched sources.
- [x] Produce a read-only report of action success, reply evidence, coverage and review counts. Keep raw customer messages and payment IDs out of exports.
- [x] Replay the 18 × 4 study offline. Verify the disputed split payment is surfaced, missing evidence is visible and the original reports remain unchanged.

### P7.3 — Calibrate a reviewed business evaluation profile
- [x] Author new DEV cases for unsupported currency, amounts, refund status, partial capture, negation and uncertainty. Collect two independent labels and reconcile disagreements.
- [x] Publish per-class confusion counts and abstentions on unseen families. Freeze the scoring version and thresholds before SELECTION. Check paraphrases and bad-agent mutations.
- [x] Add an opt-in joint outcome and dashboard breakdown. Unreviewed claims must not count as verified success. Recheck old profiles, evidence isolation and critical regression blocking before considering a default change.

Exit condition. Report operational and semantic results independently, surface the false positive in the pilot and require independent calibration before using the profile for release.

## P8 — Compose replaceable evolution algorithms (6–10 days)

Separate a recipe from its search operators. Preserve the existing proposer, screening, gate and spend contracts. HEL recipes must be distinguished from upstream GEAR implementations.

### P8.1 — Introduce a versioned algorithm registry and typed configuration
- [x] Register explicit built-in recipes combining proposal source and screening policy. Allow trusted Python composition without loading code from configuration. Expose compatible settings and capability restrictions.
- [x] Reject unknown recipes, conflicting overrides and invalid survivor counts before any model call. Retain all legacy CLI behavior when no recipe is selected.
- [x] Test resolution, versioned identities and deterministic-only screening. Document which components remain fixed.

### P8.2 — Run named recipes through the existing evolution loop
- [x] Expose recipe selection and inspection through the CLI. Route both single and multi-round runs through the same resolution path.
- [x] Persist recipe identity and effective options in configuration hashes, history scope and reports. Keep old stores readable. Keep all finalists subject to the same full gates.
- [x] Compare default and explicitly equivalent deterministic recipes offline, exercise staged selection and budget termination, and verify no held-out outcomes reach proposal generation.

### P8.3 — Extend operator coverage and run a matched replay
- [x] Add pluggable parent selection, rank and stopping operators with deterministic ties. Include an opt-in bounded critic or playbook proposal operator and charge all calls.
- [x] Reproduce the frozen comparison with equal DEV allocations. Report winner recall, missed eligible candidates, overhead, NO_CHANGE, paired quality and total evaluation cost.
- [x] Test a faulty operator, exhausted budget and restart. Require fresh evidence before changing the default or claiming upstream algorithm parity.

Exit condition. Two or more selectable recipes work on the same fixtures, have distinct provenance and cannot bypass budget, split or release controls.

## P9 — Isolate executable tool evolution (10–16 days)

Extend declarative mutation only after a reviewed execution boundary exists. Reuse the Harbor fixture for smoke tests.

### P9.1 — Specify the threat model and allowed edit surface
- [x] Inventory trust boundaries, host paths, secrets, network, verifier and artifact channels. Define allowed tool sources, typed inputs and bounded outputs.
- [x] Reject edits to manifests, tests, scorers, dependency locks and gates. Require a reviewed image digest and explicit capability declarations.
- [x] Review the design and record a go/no-go decision. Keep executable edits disabled until approved.

### P9.2 — Build a disposable constrained runner
- [x] Mount immutable inputs, a disposable workspace and no credentials. Enforce OS network isolation, CPU, wall time, process, memory and output limits.
- [x] Run a trusted external verifier and record image, patch hash, exit reason and limits. Cancel all child processes on timeout.
- [x] Test containment with harmless denied operations and resource limits. On unsupported hosts refuse execution.

### P9.3 — Evaluate a sandboxed tool patch
- [x] Add an opt-in tool patch type with provenance, static validation and conformance tests. Start with a pure payment reconciliation helper.
- [x] Compare reference and candidate on duplicates, split payments and missing data. Require deterministic replay and zero unexpected writes.
- [x] Demonstrate rejection and rollback to the immutable parent. Keep deployment behind independent human approval.

Exit condition. One isolated tool experiment is reproducible and negative tests prove the runner refuses missing isolation.

## P10 — Select a model under cost and quality constraints (6–9 days)

Turn the one-off Haiku and Sonnet comparisons into a repeatable, provider-independent study. Reuse the P7 evaluation profile.

### P10.1 — Define model cards and a frozen comparison matrix
- [x] Specify provider model ID, effort, context limit, tool support, rates, cache terms and pricing date. Refuse missing prices or incompatible features.
- [x] Freeze task families, repeats, model × harness cells, randomized execution blocks and paired noise controls. Distinguish model-only changes from prompt changes.
- [x] Validate an offline two-by-two matrix including incomplete cells and archived rates.

### P10.2 — Measure total cost and quality per configuration
- [x] Collect action scores, reply coverage, business failures, wall-time distributions, input/output tokens and actual or estimated costs by role.
- [x] Reconcile request IDs, caches, retries, tools, orchestration, evaluation and proposal costs. Separate one-time optimization from recurring execution.
- [x] Replay the archived studies and test missing receipts, censored runs and unknown prices. Never extrapolate savings from unequal scopes.

### P10.3 — Recommend the cheapest eligible configuration
- [x] Predeclare non-inferiority margin, safety, coverage and p95 limits. Use paired family intervals and report uncertainty for rare failures.
- [x] Show the quality/cost frontier, disqualifications, break-even volume and the current baseline. Abstain on ties without adequate evidence.
- [x] Verify cheaper but unsafe and underpowered fixtures do not win. Export a signed-off recommendation separately from deployment.

Exit condition. A reproducible matrix explains the recommended configuration or abstention, its evidence and costs.

## P11 — Route uncertain requests and escalate safely (7–11 days)

Use P10 configuration evidence and P12 challenge cases. Routing decisions may use only signals available at request time.

### P11.1 — Define a constrained routing policy
- [x] Define allowed models, uncertainty signals, risky intents, manual-review fallback, maximum hops and per-request budget.
- [x] Forbid gold labels and future outcomes as features. Validate deterministic policy decisions against recorded inputs.
- [x] Test unavailable models, contradictory payment records, low budget and manual escalation without side effects.

### P11.2 — Implement handoffs without duplicate writes
- [x] Separate read/plan from write execution. Pass a minimal redacted state summary, policy version and idempotency key.
- [x] Recheck current state before mutation and reconcile unknown writes after timeouts. Never repeat an unconfirmed refund.
- [x] Exercise failure, fallback, cancellation and repeated handoff on the digital twin. Account for all model calls.

### P11.3 — Compare routing in shadow mode
- [x] Compare fixed cheap, fixed strong and routed policies on identical family blocks with a frozen traffic mix.
- [x] Measure handoff rate, unnecessary escalations, missed risks, aggregate cost, business failures and measured p95. Include human-review costs separately.
- [x] Rehearse rollback and abstention on a regression. Shadow evaluation must not issue real writes.

Exit condition. Routing has evidence against both fixed baselines and a tested fallback. Live enablement is a separate decision.

## P12 — Build independent challenge sets from failures (5–9 days)

Extend the benchmark with difficult business decisions and auditable lineage. Treat newly generated tasks as DEV until reviewed.

### P12.1 — Mine DEV failures into reproducible scenario seeds
- [x] Cluster by cause and action. Strip identifiers and store source split, template digest, seed and expected invariant.
- [x] Include failures where the action was correct but the explanation was misleading. Reject SELECTION, sealed and unreviewed private sources.
- [x] Recreate the same sanitized scenario from a seed and verify no hidden text appears in logs.

### P12.2 — Generate contrastive families and test the scorer
- [x] Vary amount, payment timing, partial refunds, ambiguous consent and conflicting status. Change one causal fact per pair.
- [x] Include counterexamples where the correct answer changes and controls where only the wording changes.
- [x] Check expected state and reply labels with deliberately broken agents. Reject ambiguous gold and duplicate families.

### P12.3 — Freeze a reviewed benchmark version
- [x] Split by family before paraphrasing, check normalized and semantic overlap and record reviewer decisions. Reserve independently authored fresh families.
- [x] Publish checksums, coverage and difficulty by category. Separate public material from sealed storage with query limits.
- [x] Run a clean offline validation and ensure no generated case modifies historical reports or crosses split boundaries.

Exit condition. Versioned challenge families expose distinct failure modes and are independently reviewed before comparison.

## P13 — Package an SDK for external agents (6–10 days)

Give an external developer one supported path from adapter registration to a replayable decision.

### P13.1 — Stabilize the adapter and experiment API
- [x] Specify typed request, output, trace, model usage, replay mode and capability errors. Expose recipes and evaluator versions without private imports.
- [x] Document compatibility policy, migration rules and minimal local-only configuration.
- [x] Run conformance tests for a deterministic adapter and a recorded stateful adapter, including missing capabilities.

### P13.2 — Add a starter project and offline quickstart
- [x] Scaffold a small third-party adapter, synthetic tasks, scorer and immutable manifest outside the HEL repository.
- [x] Provide commands for evaluation, replay, evolution and report generation without network credentials.
- [x] Run the example from a clean environment and verify output paths, useful errors and no writes outside the workspace.

### P13.3 — Exercise integrations and prepare distribution
- [x] Verify CLI and SDK results agree on identical fixtures. Document unsupported runtime modes and the one-task Harbor bridge.
- [x] Build and install a wheel in a clean environment. Review dependency pins, licenses, privacy, credentials and archived data exclusions.
- [x] Capture a release checklist and migration example. Package publication requires separate approval.

Exit condition. A clean consumer install can reproduce one full offline improvement cycle without importing HEL internals.

## P14 — Compare HEL and GEAR under matched conditions (6–10 days)

Separate full-engine evaluation from the earlier retrospective sampler replay. Freeze the protocol before collecting comparative results.

### P14.1 — Preregister the comparison and stopping rules
- [x] Pin both revisions, permitted mutations, starting harnesses, task sets, optimizer and executor model versions, effort and seeds. Specify equivalent task interfaces.
- [x] Freeze wall and spend ceilings, repeats, minimum detectable gain, matched quality and family intervals. Include failed attempts and optimization overhead.
- [x] Define a primary outcome, secondary metrics, missing-run policy and no-winner criteria. Have an independent reviewer check holdout isolation before execution.

### P14.2 — Build the common runner and prove offline parity
- [x] Use independent stores with a shared external evaluator and equivalent tool permissions. Exercise actual upstream search, not just its sampler.
- [x] Validate identical starting outcomes, costs and task exposure. Log all differences in caching, retries, supported operators and provisioning.
- [x] Apply identical stops and reject unmatched budgets. Demonstrate a complete dry run without credentials or sealed queries.

### P14.2b — Independent offline search

- [x] Run five generations of HEL, upstream GEAR GEPA and a random mutation control with equal execution budgets across five seeds.
- [x] Lock all generation decisions before scoring 50 new public queries and report paired family intervals.
- [x] Audit candidate lineage, all 32,580 evaluated observations and differences in feedback use. See [results](research/p14b/README.md).

### P14.2c — Measure offline execution savings

- [x] Add staged HEL Hybrid screening and evaluate only missing requested tasks.
- [x] Run all four arms over five seeds and lock 120 decisions before challenge scoring.
- [x] Reconcile adapter calls and rescore all 36,726 observations. See [results](research/p14c/README.md).

### P14.3 — Run and review a controlled head-to-head study
- [ ] Require prior live budget authorization, P6.2 noise evidence and frozen P7/P12 evaluation. Run both engines with matched opportunities and keep negative results.
- [ ] Evaluate one frozen finalist per engine against the same independent task families under a reviewed release protocol. Prevent feedback into search.
- [ ] Report paired effectiveness, safety, total spend, time to target, cost per success and limitations. Separate ablations from the primary study. No public claims without review.

Exit condition. An independent reviewer can reproduce the decision or explain why the comparison is inconclusive.
