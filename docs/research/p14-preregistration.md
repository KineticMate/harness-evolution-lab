# P14.1 · HEL and GEAR offline preregistration

The [frozen protocol](p14-offline-v1/frozen/protocol.json) covers a future
compatibility check on public synthetic DEV data. The [admission record](p14-offline-v1/frozen/admission.json)
keeps execution disabled. Neither engine ran in this phase. The earlier
[sampler replay](gear/README.md) is outside the study.

## Question and scope

Can the two engines evaluate the same two states under identical conditions
and return matching exposure, costs and outcomes to one scorer? The dry run
can establish compatibility only. Its outcome is always **NO_WINNER**.

The [request](p14-offline-v1/request.json) pins GEAR at
[8759626](https://github.com/rsi-gear/gear/tree/8759626a91fbaf8955696489fff9e57427032d6a)
and HEL at 5886af5 with SHA-256 values for 15 working-tree files. The HEL
checkout includes local changes. Both sides use the same local deterministic
proposer and search agent, with no paid optimizer or executor. The only edit
allowed changes `negation_handling` from `off` to `filter` in
`policies/constraints.yaml`. P9 tool evolution and P11 routing are excluded.

The [public task manifest](p14-offline-v1/task-manifest.json) binds the catalog,
117 DEV tasks and the starting search-agent-v0.1.0 harness. Each engine has
one attempt for each of seeds 11 and 29. Each attempt evaluates one complete
baseline block and one complete candidate block. This permits 468 task
executions per engine. The combined wall limit is 1,800 seconds and total
spend is zero USD. No selection, sealed or customer data may enter the study.

## Scoring and stops

The [common evaluator](../../hel/studies/gear_evaluator.py) owns the labels.
The [interface](p14-offline-v1/evaluator-contract.md) exposes only task ID and
query to the executor. A response reports task and harness IDs, status and
up to five distinct catalog IDs. The evaluator rejects unequal or duplicated
exposure and computes scores after receiving a complete block. Unit tests use
stub rankings. This API boundary still requires process isolation in P14.2.

For each family, average success over its tasks and seeds before taking
the equally weighted mean across families. Report paired family differences
with a 95% percentile bootstrap over 10,000 resampled families. The five-point
gain is a reporting threshold. Power to detect it has not been demonstrated.
Report protected regressions, safety failures, total evaluations, wall time,
failed attempts, retries, cache use, evaluator work and optimization overhead.
Human cost is separate. Log each attempt, including crashes, against its ceiling.

Stop both arms on missing receipts, unequal access, unmatched budgets,
missing paired blocks, safety failures or protected regressions. Preserve
failures and never impute a missing score. A later live study needs its own
protocol, P6 noise clearance, frozen P7/P12 evaluation, independently reviewed
holdout protection, explicit budget and a fresh execution decision.

## Independent review and next boundary

On 2026-12-16 an independent agent reviewed data isolation, identified gaps
in path validation and missing control-plane pins, then verified the corrected
protocol. Its repeated preflight reproduced both files byte for byte for
`b9a9bb2d68ec50fa5a93c29125f9a9f439a2218d9ae1c1975bfa206588088e48`.
Review covered public-only inputs and preregistration. The execution gate
remains closed. No human approval for a live comparison is recorded.

P14.2 still needs separate process and storage boundaries, the actual upstream
search loop, permission checks, matched receipt accounting and parity tests.
The shared evaluator is its first component. Before execution, pin the complete
runner and obtain independent review of the integrated boundary.

## Reproduction

Use the reviewed checkout. A new HEAD requires a new protocol. The
[template](p14-protocol.template.json) is for authoring a future request.

```bash
out=$(mktemp -d)
p=docs/research/p14-offline-v1
.venv/bin/python scripts/freeze_gear_protocol.py "$p/request.json" "$out/check"
cmp "$out/check/protocol.json" "$p/frozen/protocol.json"
cmp "$out/check/admission.json" "$p/frozen/admission.json"
.venv/bin/pytest -q tests/test_gear_comparison.py tests/test_gear_evaluator.py tests/test_gear_offline.py
```
