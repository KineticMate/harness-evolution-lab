# ADR-0016 · Invocation budgets and DEV experience

Implemented locally 2026-12-16. Supersedes the post-call spend guard in ADR-0012
and aggregate feedback to proposers in ADR-0006. Release policy is unchanged.

## Reservation and accounting

One invocation of evolution shares a process-local ledger across all rounds and
evaluation threads. Independent CLI runs, evaluations and live replays have their
own ledgers. Model-backed MCP tools require an explicit cap. A standalone round
shares an enclosing ledger when present. No cross-process quota is implied.

Before dispatch, reserve the serialized request byte count plus a framing margin
of 512 input tokens and the configured maximum output tokens at the configured
model's rates. The SDK adapter reserves the whole per-task budget because it owns
the internal loop. These bounds are assumptions. Provider formatting, server-side
fallback prices and SDK overruns can invalidate them. On an unexpected overrun,
record the amount, stop new dispatches and mark the comparison incomplete.
Existing workers can finish reserved calls. An early refusal can leave unused
funds when another worker later returns unused capacity.

Direct Anthropic clients disable hidden retries. One explicit retry of a failed
stochastic task gets its own accounting. The SDK adapter meters whole queries.
A failed operation with no usage consumes its reservation as an unknown-cost
bound. A cache hit costs zero additional dollars. Repeat indices and run IDs
identify executor samples. Proposers and future critics use the same reservation
contract. There is no separate critic model in this version.

Read spend.json for the invocation and spend.jsonl for individual entries.
The actual_usd field on an entry is the amount reconciled against the cap.
Its cost_basis distinguishes estimated_usage from unknown_bound. The report
separates estimated_usage_usd, unknown_bound_usd and billed_usd. The latter is
null when any charged operation lacks a confirmed bill. None of the current
live adapters retrieves invoices. Token-derived costs are API equivalents.
Simulated tool units are excluded. Reports are written on normal exit and
handled exceptions. A process kill can lose the current in-memory ledger.

An unfunded comparison returns INCOMPLETE (CLI exit 2). Discard the partial
round, retain prior completed decisions, and inspect incomplete.json. No
incomplete round can authorize a release or supply measured experience.

## Experience

Persist measured DEV attempts under experience/<scope-key>.jsonl. Scope includes
adapter, fixture, dataset version and split checksums, scoring profile, manifest
surface, gate, proposer, seed, screening settings, candidate count and repeat count.
Resume admits only the same baseline SHA. Earlier records without that scope are
ignored. Reconstruct outcomes from DEV evidence. Do not copy SELECTION verdicts
or sealed cases into prompts. The selection decision still determines which
champion starts the following round. The resume.json audit reports compatible
records, skipped rows and round imports. The artifact store assumes a trusted
local single writer as in ADR-0001.
