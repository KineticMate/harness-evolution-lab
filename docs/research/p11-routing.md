# P11 offline constrained routing

P11 is an offline policy and digital-twin exercise. It does not invoke a model,
read private traffic, write an external system, or deploy a route.

`hel.control.routing.route` accepts only pre-execution signals: declared intent,
contradictory-record and uncertainty flags, model availability, and bounded cost
estimates. It has no gold label, result, future outcome or customer score field.
It uses the normalized P10 evidence contract to select only a currently eligible
configuration. Contradictions, risky or uncertain intents, unavailable models and
ineligible evidence go to manual review; an estimate above the explicit
per-request cap abstains. Unknown pricing also abstains. Policies are versioned
and permit exactly one model hop; cancellation turns a decision into abstention
before execution.

`plan_handoff` separates the read phase from execution. It needs a valid route,
an explicit independent refund authorization, matching request ID, intent,
payment ID, amount and policy version. The executor requires the current
decision and refuses cancellation or policy drift after planning. The routing decision never authorizes a refund by itself. Manual
review, abstention and cancellation are refused. The plan carries only payment
ID, amount and captured status with the decision and authorization bindings. A
stored digest detects alteration of the bound values before execution. The
executor rechecks the redacted state, records the plan, then uses a conditional
write in the disposable twin. A recorded handoff without a confirmed refund is
always `unknown` and is never retried under another key. `execute_handoff` is a
legacy twin test helper. It is separate from the authorized plan path and has no
routing or external action authority.

`account_model_calls` records every attempt, including charged errors and
cancellations. The offline handoff path invokes no model. This accounting
contract is for a future shadow executor and prevents failed attempts from
disappearing from aggregate cost reports.

`hel.studies.routing.summarize_shadow` is a deterministic aggregation of supplied
operational observations. It compares fixed cheap, fixed strong and routed cost
on the same frozen request IDs; reports routed p95 latency, manual-review cost,
routing risks, and only the newly added failure/unsafe request IDs. Empty evidence
and any added unsafe observation produce `NO_CHANGE`.

Run the local contract tests with:

```bash
.venv/bin/pytest -q tests/test_routing.py
.venv/bin/ruff check hel/control/routing.py hel/studies/routing.py scripts/run_routing_shadow.py tests/test_routing.py
.venv/bin/mypy hel
```

The route tests use synthetic evidence. Historical P10 evidence received an
ABSTAIN decision. This code has no actual model invocation, external
idempotency store, live traffic, human-review queue or concurrency guarantee.
The conditional write exists only in the disposable twin. Tests simulate
a timeout after recording the key. A repeat under either key stays unknown.
Authorization is trusted test input. The digest is an integrity check and
carries no authentication authority. See the [archived model comparison](p11-archive.md)
and [P12 evaluator rehearsal](p11-shadow.md).
