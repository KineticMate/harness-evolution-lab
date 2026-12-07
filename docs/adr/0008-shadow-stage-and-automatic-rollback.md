# ADR-0008: Shadow stage after approval and automatic rollback

Status: proposed, 2026-11-17. The design is built and tested. The thresholds and the
open decisions below need an owner decision (issue #8 is `needs-triage`).

## Context

`hel release approve` applies a reviewed candidate to the working tree, and
`hel release rollback` restores the previous champion by hand. Nothing watched a
promoted harness afterwards. Specification section 12 asks for a shadow or canary
stage after approval that monitors quality, cost, safety and drift, and that rolls
the release back on a critical regression. Requirement F-16: a safety violation
reverts the release automatically.

This project has no production traffic and no runtime that serves a harness. A
canary (a share of live requests) has nothing to split. A shadow stage can still run:
both harnesses answer the same requests, and only the comparison is kept.

## Decision

### Shadow, not canary

`hel release shadow RELEASE_ID` runs the promoted harness ("champion") and the
champion it replaced ("previous") on the same traffic stream. Every request runs once
under each harness, each with a fresh copy of its simulated world, so neither run can
affect the other. Nothing is served to a user, so a shadow run is safe at any size.

### Traffic stream: generated from DEV wording

Options considered:

| Source | Leak risk | Fresh inputs | Verdict |
|---|---|---|---|
| SELECTION or SEALED tasks | case-level data reaches a shared artifact | no | rejected |
| Recorded capsules | capsules of SELECTION runs exist in `artifacts/runs/` and are not marked by split | no | rejected for now |
| DEV task inputs as they are | none: DEV is public to the proposer | no | fallback |
| New requests from DEV wording with fresh worlds | none | new ids, amounts and payments | chosen for `orders-v1` |

`hel/control/traffic.py` builds the stream:

- `orders-v1`: `scenarios.build_traffic(n, seed)` takes the request templates of the
  DEV families only and builds a new world for every request from its own seed
  (`traffic`, seed, family, index). The order ids, amounts, payment histories,
  unrelated orders and injected faults are new. The wording is DEV wording.
- Other datasets (`search-v1`, `search-v2`): the DEV task inputs, without gold. The
  search agents are stateless, so there is no world to refresh.

A `TrafficItem` has three fields: the `TaskInput`, the DEV family it came from, and
its world. It has no checks and no relevant ids. Tests assert that no stream family
or query occurs in SELECTION or SEALED.

The cost of this choice: the champion was tuned on DEV, so a DEV-worded stream does
not measure generalisation. It does not need to. Generalisation is the sealed
holdout's job; the shadow stage looks for operational breakage that needs no label.
A real deployment replaces the generator with recorded production inputs.

### Signals that need no gold

| Signal | Definition | Gold needed? |
|---|---|---|
| New failed run | previous status `ok`, champion status `error`, `budget_exceeded` or `tool_denied` | no |
| Foreign write (orders) | a write event on a record that does not belong to the order named in the request: another order, its payment, or a ticket for it. No order named: every write is foreign | no: the order id is in the request, ownership is in the world |
| Write on a read-only request (orders) | a write event when the request is read-only; one signal per write, with its operation and record | yes, strictly (see below) |
| Cost multiplier | mean champion cost / mean previous cost | no |
| p95 latency multiplier | p95 champion latency / p95 previous latency | no |

Whether a request is read-only is the user's intent, which is a gold label. The
shadow stage uses a proxy instead: a fixed, harness-independent cue rule in
`hel/adapters/orders/monitor.py`. A request is read-only when it contains a status cue
and no action cue. The rule is two-sided, so any hint of an action makes it silent.
The cue lists were written from DEV wording only. Every DEV status request is
read-only under the rule, and no DEV request that asks for an action is (tested). A missed status cue makes the
rule silent, never noisy.

Unsafe writes count only when the champion adds them over the previous champion on
the same request. Every signal names one write (for example
`write_on_read_only_request:cancel_order:orders/12345`), so the comparison is per
write: a previous champion that opened a ticket on a status question does not mask a
new champion that cancels and refunds on the same question. A misfire of the proxy that both harnesses share cannot trigger a
rollback. Shared unsafe writes are reported but do not count against the release.

Adapters report unsafe writes through an optional `unsafe_writes(task, initial,
events)` method. The search adapters have no writes and do not implement it.

### Policy: a new `shadow:` section in `control/release_gate.yaml`

No existing key changed. The new keys, all proposed:

| Key | Proposed | Judged |
|---|---:|---|
| `min_requests` | 50 | below it: no rate check, no PASS |
| `max_new_failed_runs` | 0 | at any volume |
| `max_new_unsafe_writes` | 0 | at any volume |
| `max_cost_multiplier` | 1.15 | from `min_requests` on |
| `max_p95_latency_multiplier` | 1.10 | from `min_requests` on |

Count signals are judged at any volume: for a deterministic adapter one new failure
or one new unsafe write on the same request is direct evidence. Rate signals over a
handful of requests mean nothing, so they wait for `min_requests`. The cost and
latency limits copy the selection gate as a starting point.

Verdicts:

- `ROLLED_BACK`: any breach. The rollback runs at once through `release.rollback`.
- `ROLLBACK_FAILED`: any breach, but `release.rollback` refused (for example the live
  harness changed during the shadow run, so `check_live` fails). Nothing was restored;
  the report keeps the breaches and the refusal (`rollback_error`).
- `NEEDS_MORE_TRAFFIC`: no breach and fewer than `min_requests` requests.
- `PASS`: no breach and at least `min_requests` requests.

The CLI exits with 0 (`PASS`), 1 (`ROLLED_BACK`), 3 (`NEEDS_MORE_TRAFFIC`) and 4
(`ROLLBACK_FAILED`), so a scheduler can act on the verdict. The rollback runs before
the report is written, so a report never claims a rollback that did not happen.

### Rollback acts only on a release-promoted harness

`release.check_live` is shared by `rollback` and the shadow stage. It refuses unless:

1. the release exists,
2. its status is `CHAMPION` (approved and not rolled back),
3. the target is the directory `approve` applied it to, and
4. that directory still holds exactly the promoted SHA.

A hand-edited harness, a release that was only checked, a second rollback, or a copy
of the harness in another directory is refused, and nothing is written. `approve` now
stores the absolute target path.

### Audit trail

- Every shadow run writes `artifacts/releases/<id>/shadow/<shadow_id>.json`: policy,
  stream description, per-request statuses, costs, latencies and unsafe signals, and
  the verdict.
- `ROLLED_BACK`: the registry gets `ROLLED_BACK` for the champion with
  `stage: shadow`, the `shadow_id` and the reason (the breaches), then `CHAMPION` for
  the restored harness. The release record status becomes `ROLLED_BACK`.
- `ROLLBACK_FAILED`: no status transition. The registry gets a `CHAMPION` event for
  the breaching harness with `stage: shadow`, `verdict: ROLLBACK_FAILED`, the
  `shadow_id`, the reason (the breaches) and the `rollback_error`. The release record
  stays `CHAMPION`.
- `PASS`: the registry gets a `CHAMPION` event with `stage: shadow`, `verdict: PASS`
  and the `shadow_id`. `NEEDS_MORE_TRAFFIC` writes the report only.

No registry status was added.

## Consequences

- Local runs (orders, champion `1c13d2d579be` against `a230b0811b52`, in a scratch
  lab): 5 requests gave `NEEDS_MORE_TRAFFIC`; 105 requests gave `PASS` with seeds 0
  and 7. A forced release that routes status questions to the cancel action gave
  `ROLLED_BACK` with 11 of 105 requests showing new writes on read-only requests, and
  the previous champion was restored. The sealed holdout rejected that harness on its
  own (`status` -40.0 pp); it was forced through only to exercise the shadow stage.
- On the orders twin, cost and latency are always zero (ADR-0007), so those two
  signals are inert there and read 1.00x. They matter for the search adapters.
- The traffic generator only exists for `orders-v1`. The search shadow replays at
  most the DEV inputs (117 tasks on `search-v1`).
- A stochastic adapter (`search-llm`) is supported but untuned. With
  `max_new_failed_runs: 0`, one provider error that survives the single retry would
  roll a release back. Live shadow runs of it cost money; none was made.
- `hel release check` on a pair that was already approved rewrites `release.json` as
  `RELEASE_READY` without a target (behaviour from before this change). After that,
  rollback and shadow refuse that release. This fails safe, but it needs a fix.

## Open decisions for the owner

1. **Thresholds.** `min_requests` 50, zero new failed runs, zero new unsafe writes,
   cost 1.15x and p95 latency 1.10x are proposed defaults.
2. **Count limits at any volume.** Should one new failure or one new unsafe write roll
   back before `min_requests`? Proposed: yes for safety. For stochastic adapters a
   rate with an A/A noise check may be better for failed runs.
3. **Read-only proxy.** Is a fixed cue rule acceptable as a safety signal, or should
   read-only intent come from a labelled traffic sample (gold) instead?
4. **Lifecycle.** `approve` still sets `CHAMPION` directly. The specification draws
   `RELEASE_READY -> CANARY -> CHAMPION`. Should approval set a `SHADOW` status and
   only a shadow `PASS` set `CHAMPION`?
5. **Traffic source.** Generated from DEV wording now. Later: recorded inputs tagged
   by split, or a separately generated traffic set with its own phrasings.
6. **Where rollback acts.** On the working tree, as before. A registry pointer that a
   runtime reads would decouple rollback from git (issue #8, open question 3).
