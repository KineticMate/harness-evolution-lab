# Adapter conformance

Implement [AgentAdapter](../hel/core/adapter.py) and register a unique ID.
Declare determinism, positive sample and concurrency counts. Validate the manifest
and freeze fixture identity including tool semantics. A worker sees only TaskInput
and harness configuration. The evaluator owns labels, world checks and scoring.
Declare stateful explicitly. Only stateful adapters with a per-run World may write. Every call, including a model call for
cassette-capable adapters, goes through ToolGateway. Emit ordered spans with
matching IDs and parent links. Report finite nonnegative costs and milliseconds.
Put `service_call()` around the call of a model provider and nothing else. HEL runs a
sample again only after such a service failure. Every other error, and a rejected
request such as a prompt that is too long, stays in the sample as a failed run.
Use a fixed fake provider for offline conformance. Never reuse that cache for live evaluation.

Run from the checkout after installing the dev extra.

```sh
python scripts/check_adapters.py --out artifacts/studies/orders-conformance.json
pytest -q tests/test_adapter_contract.py tests/test_tau_retail.py
```

The probe runs every orders-v1 DEV task twice without cache, compares both
cassettes and outcomes, then requires identical playback with zero live calls.
A scripted support agent passed 63/105 and the tool loop with ScriptedSupportModel
passed 105/105 on the pinned v0.1.0 harnesses. The latter uses a domain-specific
oracle-like script. This measures plumbing and scoring only. The first sample
set incurred 0.056701 simulated model USD for the loop, zero provider spend.
The report separates tool units. Per-adapter fixture hashes also cover each
implementation's own schemas. The dataset checksum and task order are shared.

For tau-retail-sdk, raise ReplayUnsupported before SDK dispatch during event
playback. Checkpoint forks resume tools and may invoke a fresh model. The lab
gives the complete brief in one turn, partitions by customer and checks final
records and required reply content. Interactive tau-bench involves a user simulator,
follow-up questions and confirmations. The resulting success rates cannot be
compared with published interactive pass-k results. See [ADR 13](adr/0013-tau-retail-agent-sdk.md).
