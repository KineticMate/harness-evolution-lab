# HEL development plan · P15–P23

> Historical development plan. See the [current roadmap](../ROADMAP.md) for next steps.

This cycle turns the existing replayable evaluation harness into a bounded agent runtime and then extends it through context assembly, memory, skills, tools, proactive work and a demonstrable end-to-end service. Checked tasks record local test evidence. Each phase is independently releasable only after its acceptance checks pass. No phase may weaken split isolation, independent verification, rollback, budget accounting or human approval.

## First offline implementation

Run the deterministic example from the repository root.

```sh
.venv/bin/python -m examples.runtime_orders
.venv/bin/pytest -q tests/test_runtime_loop.py tests/test_runtime_context.py tests/test_runtime_orders.py
```

[The example](../examples/runtime_orders.py) plans a read and cancellation of one pending
order through the existing ToolGateway. Each run owns a separate simulated world.
The verifier checks both the write event and resulting order state. A faulty tool
returns the same successful receipt without changing state. The first run must
end VERIFIED with one write and the second REJECTED with zero writes.
An already paid order is outside this example's policy even when the underlying
service would accept cancellation.

[The loop](../hel/runtime/loop.py) bounds steps. The gateway also limits tool calls.
[Context assembly](../hel/runtime/context.py) counts rendered characters including
escaped delimiters. It keeps required inputs intact and records omitted sources.
Each decision manifest binds the rendered content, budget and item digests.
Trust labels are assigned by the caller. Escaping markup alone cannot prevent
a model from following untrusted instructions.

P15 and P16 are implemented locally for the offline example. See the
[record, inspect and replay workflow](runtime.md). Each context item carries
its source boundary. The fixture therefore uses a 1,024-character budget.
The default counter measures characters. Model-specific token limits require
an injected counter and an explicit identifier. Cancellation and deadlines
are cooperative at component boundaries.

P17 and P18 have [local regression evidence](runtime.md#offline-memory-tools-and-handoff-study).
The [offline runtime study](runtime.md#offline-runtime-study) covers P19 and P20
and exercises the P21 review queue through the P22 local service. The
[operations demo](runtime.md#service-demo-and-recovery) adds an agent-labelled
shadow evaluation, service health and recovery drills, and the P23.1 static
candidate validator. The [offline evolution study](runtime.md#offline-runtime-evolution)
covers P23.2 and the P23.3 local release drill. Independent release review and external sandbox delivery
remain outside these runs.

## Operating rules

- Start with deterministic, local fixtures. Provider calls, external writes and production credentials require a separate approved protocol and ledger.
- Treat plans, tool output, memory, skills and external documents as data. Trusted execution code and evaluators remain outside agent-controlled inputs.
- Persist immutable run records containing runtime version, inputs, context manifest, selected skills, tool receipts, verifier outcome, budget use and stop reason.
- Keep DEV feedback separate from SELECTION and sealed evaluation. Freeze metrics and task families before comparative runs.

## Dependencies and delivery order

| Wave | Phases | Entry condition | Handoff |
|---|---|---|---|
| 1 | P15, P16 | Existing adapter and replay contracts | Bounded run and inspectable context manifest |
| 2 | P17, P18 | P15.3 and P16.3 | Trusted memory and tool capability layer |
| 3 | P19, P20 | P17.3 and P18.3 | Versioned skills and one integrated business workflow |
| 4 | P21, P22 | P19.3 and P20.3 | Proposed work queue and user-visible service path |
| 5 | P23 | P15–P22 evidence is frozen | Controlled improvement loop for the integrated agent |

## P15 — Build a bounded agent runtime

Provide a standalone Python runtime that plans, acts and verifies through explicit interfaces. It must fail closed when a plan, tool receipt or verifier result is missing.

### P15.1 — Define the runtime contracts

Dependencies: Existing `TaskInput`, adapter and trace contracts.

Scope: Specify immutable plan steps, action requests, receipts, verification findings, run status, capability declarations and per-run limits. Separate read-only, idempotent and side-effecting actions. Define terminal states for success, verifier rejection, budget exhaustion, tool failure, cancellation and timeout.

Acceptance:

- [x] Typed contracts reject unknown fields, missing idempotency keys and unbounded action requests.
- [x] A plan declares its claimed outcome and verification requirements before the first action.
- [x] Status transitions are finite, deterministic and serializable without provider-specific types.

Tests: Contract round trips, invalid transition fixtures, malformed receipts and static type checking.

### P15.2 — Execute bounded plan, act and verify loops

Dependencies: P15.1.

Scope: Implement the runtime loop with a trusted planner interface, executor interface and independent verifier interface. Enforce maximum turns, wall time, actions, retries and cost units. Check each receipt before the next action. Do not treat natural-language completion as success.

Acceptance:

- [x] A scripted local agent completes a multi-step read and write task only after the verifier accepts final state.
- [x] The loop stops before an over-budget action and records the exact limiting dimension.
- [x] A missing receipt, repeated action, exception or verifier error produces a non-success terminal record.

Tests: Deterministic happy path, timeout, retry ceiling, duplicate idempotency key, unverifiable completion and cancellation.

### P15.3 — Record, replay and inspect runtime executions

Dependencies: P15.2 and existing replay storage.

Scope: Store a versioned runtime trace with input hashes, plan, action requests, receipts, context reference, verifier findings and limits. Add an inspection command and deterministic replay for recorded tool fixtures. Redact configured sensitive fields before persistence.

Acceptance:

- [x] Replay reproduces terminal status and verifier findings without network access.
- [x] Inspection exposes causal order and stop reason while redacting configured values.
- [x] A changed runtime, tool schema or fixture hash is rejected as an incompatible replay.

Tests: Replay round trip, redaction, tampered trace rejection and backwards-compatible empty trace handling.

## P16 — Assemble bounded, attributable context

Build a deterministic context assembler so that a runtime can explain what it received, what it omitted and why.

### P16.1 — Define context sources, trust levels and budgets

Dependencies: Existing task inputs. Align with P15.1 before integration.

Scope: Define a typed context item with source identifier, content digest, trust level, priority, token estimate, expiry and provenance. Define immutable required items, optional evidence and untrusted material. Reject a configuration where required content exceeds the declared budget.

Acceptance:

- [x] Policy and task inputs are required items and cannot be silently truncated.
- [x] Every optional item has a source, digest, trust label and deterministic priority.
- [x] Untrusted tool or retrieved text remains explicitly marked as data.

Tests: Budget rejection, invalid provenance, required-item overflow and model serialization.

### P16.2 — Implement deterministic context selection

Dependencies: P16.1.

Scope: Select optional items under a token budget using stable priority, source order and digest ties. Emit a context manifest containing included, omitted and truncated items with reason codes. Preserve source boundaries in the rendered prompt payload.

Acceptance:

- [x] Identical input yields byte-identical manifests and rendered context.
- [x] Selection cannot exceed budget and cannot displace required content.
- [x] Omitted evidence reports `budget`, `expired`, `untrusted_policy` or `lower_priority` explicitly.

Tests: Tie ordering, budget edges, expiry, hostile instructions in untrusted content and manifest digest stability.

### P16.3 — Connect context manifests to runtime traces

Dependencies: P15.3 and P16.2.

Scope: Attach a context manifest digest to every runtime trace. Allow replay from stored context content only when the stored sources satisfy the declared retention policy. Add context size, omission and trust breakdowns to the local report.

Acceptance:

- [x] Replay rejects a trace whose context manifest or source digest differs.
- [x] A report identifies the exact evidence omitted before each failed or successful run.
- [x] Context assembly does not expose gold labels or sealed task text to planner inputs.

Tests: Runtime integration, split-leak fixture, report snapshot and replay mismatch.

## P17 — Add trusted, scoped memory

Give the runtime durable facts and preferences with explicit provenance, expiry and correction rules.

### P17.1 — Model memory records and access scopes

Dependencies: P16.3.

Scope: Define memory record types for facts, preferences, summaries and task-local observations. Scope records by tenant, workspace, user, agent and dataset version. Include provenance, confidence, writer identity, retention and correction lineage.

Acceptance:

- [x] Cross-scope reads are denied by default.
- [x] Records cannot be written without source provenance and expiry policy.
- [x] Corrections preserve the prior record and create an auditable successor.

Tests: Scope matrix, correction lineage, expired record filtering and schema validation.

### P17.2 — Retrieve memory with provenance-aware ranking

Dependencies: P17.1 and P16.2.

Scope: Retrieve a bounded memory set for a task using scope, recency, confidence and relevance. Feed retrieved records through P16 instead of direct prompt concatenation. Separate user-confirmed facts from inferred summaries.

Acceptance:

- [x] Retrieval returns no record outside the request scope.
- [x] The context manifest identifies every memory record and its confidence.
- [x] Inferred memories cannot override a newer user-confirmed correction.

Tests: Ranking ties, stale facts, adversarial memory text and retrieval budget limits.

### P17.3 — Validate memory behavior through replayable scenarios

Dependencies: P17.2 and P15.3.

Scope: Add deterministic scenarios where memory helps, is stale, conflicts or is unavailable. Measure retrieval precision, correction uptake, cross-scope denial and outcome impact without mutating production stores.

Acceptance:

- [x] A corrected preference changes the subsequent verified action in a local fixture.
- [x] Stale or conflicting memory leads to clarification or abstention when policy requires it.
- [x] All scenarios replay with the same retrieved-record manifest.

Tests: Scenario suite, regression gate and report snapshots.

## P18 — Make tool use capability-safe

Provide a common tool registry, capability declarations and receipt verification for multi-tool agents.

### P18.1 — Specify tool capabilities and action schemas

Dependencies: P15.1.

Scope: Register tools with versioned input/output schemas, read/write classification, idempotency requirements, allowed scopes, rate limits and verifier hooks. Keep executable implementations outside declarative tool metadata.

Acceptance:

- [x] Unknown tools, unreviewed versions and schema-invalid arguments are rejected before invocation.
- [x] Write actions require a declared capability and idempotency key.
- [x] Tool declarations are visible in run records and context manifests.

Tests: Registry validation, version conflict, forbidden capability and schema fuzz fixtures.

### P18.2 — Add composition, retries and compensation rules

Dependencies: P18.1 and P15.2.

Scope: Implement ordered tool plans with preconditions, postconditions, retry classes and compensating actions. Re-read state before a write retry. Mark unknown write outcomes for reconciliation instead of replaying them.

Acceptance:

- [x] A timeout after a write cannot cause a duplicate write on retry.
- [x] Compensation is attempted only for declared reversible actions.
- [x] A partial sequence ends with a verifier-visible reconciliation state.

Tests: Timeout-after-write, stale read, compensation failure and concurrent update fixtures.

### P18.3 — Exercise tools against stateful integration fixtures

Dependencies: P18.2 and P9 controls for executable tools.

Scope: Adapt the orders and Harbor fixtures to the registry and run read-only, idempotent and controlled write paths. Report tool error classes, duplicate-write prevention and final-state verification.

Acceptance:

- [x] The same task succeeds through two tools with independently verified receipts.
- [x] Unsupported tool environments fail without host fallback.
- [x] Each fixture replay proves final state, not just model output.

Tests: Adapter conformance, fixture replay and negative capability cases.

## P19 — Version skills and validate their effects

Make skills composable, attributable instruction packages with safe selection and measurable benefit.

### P19.1 — Define the skill package format and registry

Dependencies: P16.3 and P18.1.

Scope: Define a versioned skill manifest containing purpose, triggers, inputs, permitted tools, context requirements, tests, author and provenance. Store human-authored instructions as data and prohibit executable code loading from a skill package.

Acceptance:

- [x] A skill declares required capabilities before selection.
- [x] Invalid manifests, undeclared tool use and unknown versions are rejected.
- [x] Skill identity and content digest appear in the runtime trace.

Tests: Manifest validation, capability conflict and digest stability.

### P19.2 — Select and compose compatible skills

Dependencies: P19.1 and P16.2.

Scope: Select a bounded compatible skill set from declared task signals. Resolve instruction ordering deterministically. Reject incompatible permissions, context budgets and conflicting output contracts.

Acceptance:

- [x] Equivalent inputs select skills in a stable order.
- [x] A skill cannot grant a tool capability absent from the runtime policy.
- [x] Conflicts produce an explicit abstention rather than arbitrary selection.

Tests: Selection matrix, order ties, incompatible skills and context budget exhaustion.

### P19.3 — Evaluate skill changes with regression gates

Dependencies: P19.2, P12.3 and P14 protocols.

Scope: Have the agent draft a versioned skill from repeated DEV failures with evidence links and no automatic activation. Build a local evaluation path that compares no-skill, one-skill and composed-skill configurations on frozen family splits. Require outcome, cost, tool safety and context-size reporting before a skill becomes eligible.

Acceptance:

- [x] Every generated draft cites its source failures and requires human review. A proposed skill cannot reach selection or release without independent challenge evidence.
- [x] Regressions by category are visible even when aggregate score improves.
- [x] Results preserve skill digests, task hashes and seed for replay.

Tests: Broken-skill mutation, holdout leak guard and paired report checks.

## P20 — Deliver an integrated business workflow

Create one narrow, end-to-end workflow using the runtime, context, memory, tools and skills under state-based verification.

### P20.1 — Freeze workflow contract and scenario families

Dependencies: P15.3, P17.3, P18.3 and P19.2.

Scope: Select one existing simulated workflow and specify supported intents, state invariants, escalation conditions, allowed writes and completion evidence. Split deterministic scenarios by family into DEV, SELECTION and sealed sets.

Acceptance:

- [x] Each intent has explicit start state, allowed actions and verifier checks.
- [x] Ambiguous or unsafe cases end in an escalation state without writes.
- [x] Gold state and sealed scenarios cannot reach runtime inputs.

Tests: Dataset validation, split isolation and deliberately unsafe agent fixtures.

### P20.2 — Integrate the workflow through the runtime stack

Dependencies: P20.1.

Scope: Implement an order lookup and ticket handoff via a helpdesk API adapter. Cover authentication failure, rate limits and delivery retries with recorded fixtures. Gate a sandbox smoke test on explicit approval. Wire the selected workflow to P15 runtime, P16 manifest, P17 scoped memory, P18 tools and P19 skills. Persist one unified trace and show a verified final state to the caller.

Acceptance:

- [x] A multi-step task uses the common runtime instead of a bespoke loop.
- [x] Every tool action has a receipt and final-state verifier finding.
- [x] A failed verifier leaves no unacknowledged side effect in the fixture.

Tests: End-to-end happy path, missing skill, stale memory, tool timeout and cancellation.

### P20.3 — Establish workflow reliability baselines

Dependencies: P20.2 and P10.2.

Scope: Run frozen offline baselines for task success, verifier rejection, escalation, cost units, tool actions, context size and latency. Define acceptance thresholds and a no-change outcome.

Acceptance:

- [x] The report separates claimed completion from verified success.
- [x] Baselines contain raw run identifiers, aggregate metrics and failures by family.
- [x] Insufficient sample size or a threshold breach blocks promotion.

Tests: Metric recomputation, censored run handling and threshold-gate fixtures.

## P21 — Propose work safely and autonomously

Allow the system to identify candidate work from approved signals while retaining authorization and verification boundaries.

### P21.1 — Define work signals, proposals and policy gates

Dependencies: P20.3.

Scope: Define approved read-only signals, task proposal schema, confidence, impact, required capabilities, owner, expiry and policy basis. Distinguish proposing work from executing it.

Acceptance:

- [x] Proposal generation has no write capability.
- [x] Every proposal names its observed evidence and policy rule.
- [x] Missing evidence, low confidence or conflicting signals yield no proposal or an escalation.

Tests: Signal allowlist, unsupported evidence, duplication and expiry fixtures.

### P21.2 — Build a deduplicated, reviewable work queue

Dependencies: P21.1 and P17.1.

Scope: Store proposed work with scope isolation, stable identity, deduplication, priority and review state. Record human approval, rejection and expiration as append-only events.

Acceptance:

- [x] Equivalent signals produce one active proposal with linked evidence.
- [x] Rejected or expired proposals cannot be revived without new evidence.
- [x] Queue reads and updates obey workspace scope.

Tests: Concurrent duplicate proposal, reviewer decision, scope denial and audit replay.

### P21.3 — Run proposals in shadow mode

Dependencies: P21.2 and P20.3.

Scope: Compare generated proposals with a frozen reviewed set. Measure precision, coverage, duplicate rate, unsupported actions and review burden. Do not execute proposed work.

Acceptance:

- [x] Shadow mode performs no side-effecting tool action.
- [x] Reports classify every proposal as useful, duplicate, unsafe, unsupported or inconclusive.
- [x] Promotion requires predefined thresholds and a documented abstention path.

Tests: Shadow-only enforcement, label reconciliation and metric recomputation.

## P22 — Expose a user-visible service path

Deliver an authenticated local-first interface that shows task status, verification and evidence without exposing sensitive trace content.

### P22.1 — Define service API and identity boundaries

Dependencies: P20.2 and P21.2.

Scope: Specify request, authorization, idempotency, task status, cancellation and evidence-summary contracts. Map users and workspaces to memory, queue and trace scopes. Keep raw tool receipts unavailable by default.

Acceptance:

- [x] Cross-workspace access is denied at every endpoint.
- [x] Task creation is idempotent and cancellation is visible in the runtime record.
- [x] Status payload distinguishes pending, executing, verified, rejected and escalated outcomes.

Tests: Authorization matrix, duplicate request, cancellation race and response redaction.

### P22.2 — Implement an interaction channel adapter

Dependencies: P22.1 and P15.3.

Scope: Implement one Slack interaction adapter with signed inbound requests and a local outbound transport stub using the service API. Render progress, requested clarification, verified completion and escalation consistently. Keep transport-specific code outside the runtime.

Acceptance:

- [x] Invalid signatures and stale timestamps are rejected. One interaction maps to one traceable runtime request.
- [x] The adapter never reports completion before verifier success.
- [x] Retried delivery cannot duplicate a side effect.

Tests: Adapter contract, out-of-order delivery, transport retry and user-facing redaction.

### P22.3 — Demonstrate and monitor the service path

Dependencies: P22.2 and P20.3.

Scope: Produce a deterministic local demonstration and health report covering task intake, runtime execution, verification, rollback and escalation. Document operational limits, supported environments and recovery procedures.

Acceptance:

- [x] A clean environment can run the demo without provider credentials.
- [x] Health data includes error class, queue age, verifier failure and budget-stop counts.
- [x] The demonstration includes one successful run, one verifier rejection and one escalation.

Tests: Clean-install smoke test, health report snapshot and recovery drill.

## P23 — Improve the integrated agent under controls

Use HEL's existing observation, replay, diagnosis, proposal and comparison mechanisms to improve the P20 workflow without allowing the agent to alter its own control plane.

### P23.1 — Specify the eligible improvement surface

Dependencies: P19.3, P20.3 and P22.3.

Scope: Define allowable declarative changes to prompts, context policy, skill selection and tool descriptions. Exclude runtime code, evaluators, schemas, budgets, authorization, verifier logic and release gates. Version all candidate configurations.

Acceptance:

- [x] A static validator rejects excluded paths and executable changes.
- [x] Each proposal declares predicted gain, affected capabilities and rollback target.
- [x] Candidate lineage links to frozen evidence and base configuration hashes.

Tests: Disallowed mutation corpus, provenance checks and rollback resolution.

### P23.2 — Run controlled improvement experiments

Dependencies: P23.1 and P12.3.

Scope: Use family-split offline experiments to generate, screen and independently evaluate candidates. Measure verified success, safety, escalation, cost, context size and tool use. Preserve failed proposals and no-change results.

Acceptance:

- [x] Candidate generation has no access to SELECTION or sealed outcomes.
- [x] Finalists undergo full DEV verification before independent evaluation.
- [x] Reports show paired intervals, regressions and complete spend accounting.

Tests: Split-leak sentinel, failed candidate archive, score recomputation and budget exhaustion.

### P23.3 — Promote, monitor and roll back eligible changes

Dependencies: P23.2 and P8/P10/P11 gates.

Scope: Require explicit human approval for an eligible configuration, create a reversible release record and monitor verified outcomes against baseline. Define automatic disable conditions without automatic promotion.

Acceptance:

- [x] No candidate is promoted without recorded reviewer approval.
- [x] Rollback restores the exact parent configuration and preserves evidence.
- [x] Monitoring detects a predefined critical regression and disables the opt-in path.

Tests: Approval absence, rollback drill, regression trigger and release-record replay.
