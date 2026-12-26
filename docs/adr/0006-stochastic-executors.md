# ADR-0006: Evaluating and evolving a model-backed agent

Status: accepted, 2026-11-15

## Context

`search-llm` puts a language model (Claude Haiku 5.5, frozen) in a tool loop. Its
harness is a system prompt, a tool description and a context policy. Three things
that held for the deterministic agent stopped holding, and each was found by
measurement, not assumed.

1. `search-v1` is saturated: the naive prompt scores 95.7% on DEV. Nothing can be
   shown on it.
2. Runs differ. An A/A test (the same harness against itself) with one run per task
   was rejected by the selection gate in 5 of 12 ordered pairs on SELECTION and 9 of
   12 on DEV: one unlucky task in a category of 18 is already -5.6 pp.
3. A proposer that never learns what its last candidate broke repeats the mistake.

## Decision

- **Model calls go through the ToolGateway** as the tool `model`. Requests and
  responses are in the cassette, so `event_playback` replays a run with no provider
  call and no API key.
- **`search-v2`** keeps every v1 family and adds requests that depend on attributes
  missing from the title: price, availability, size fit, material class and
  combinations. Gold is still computed from attributes only.
- **Repeats, not looser thresholds.** A stochastic adapter declares `repeats = 3`.
  A task's score is its pass rate over the repeats; a critical task regresses when
  its pass rate drops by 0.5 or more. `control/release_gate.yaml` is unchanged, and a
  deterministic adapter (`repeats = 1`) behaves exactly as before.
- **`hel eval noise`** runs the A/A comparison and prints the gate's verdict on it.
- **Attempt history.** Each round hands the proposer its earlier attempts: diff,
  prediction, measured DEV effect per category, examples of DEV tasks the attempt
  broke, and the gate's reasons on held-out tasks. Held-out feedback is aggregate
  only (category and size of a regression); cases never leave the Evaluation plane.
  A proposer with `learns_from_history` gets `--patience` rounds without a winner.
- **Per-search fields** (`on_request_fields`): the agent can ask for an attribute for
  one search instead of the harness paying for it on every search.
- Cost is USD from token usage. Latency is estimated from output tokens, because wall
  time would add provider jitter to a gated metric.

## Consequences

- With 3 repeats the A/A false-rejection rate fell from 42% / 75% to 15% (3 of 20
  three-against-three splits on each split). It is not zero: some tasks are unstable
  across runs, so a candidate still has roughly a one-in-seven chance of being
  rejected for noise. More repeats cost linearly.
- Passing aggregate held-out reasons to the proposer treats SELECTION as an ordinary
  validation set. It will be overfitted over many rounds; the sealed holdout remains
  the only unbiased estimate and is still limited by the query ledger.
- Evaluation cost is three times higher. The whole experiment below cost about
  USD 6.5 in agent calls plus a few dollars of proposer calls.
- Failed runs of a stochastic adapter are retried once and never cached, so a
  provider error is not scored as a task failure. Replaced on 2026-12-26, see the last addendum.

## Addendum: limits relaxed by the owner, release still refused

On 2026-11-15 the owner raised `max_cost_multiplier` to 1.15 and
`max_category_regression_pp` to 10.0. One recorded candidate became eligible on
SELECTION (+19.4 pp, cost 1.13x). The sealed holdout measured +18.0 pp
(95% CI [+2.7, +34.1]) but cost 1.17x and a -16.7 pp regression in `broad_intent`,
so the release was rejected and nothing was promoted. One of five holdout checks for
`search-v2` is used.

## Addendum: DEV smoke applies the constraint gate

The rejected release had regressed `broad_intent` on DEV before it ever reached
SELECTION; DEV smoke only checked the overall delta. DEV smoke now runs the same
constraint checks as SELECTION, so a regression the proposer can see is stopped
there and does not spend a holdout check. Attempt evidence also carries the
champion's behaviour on each broken task and the gate limits.

Knowing that `broad_intent` was the problem came from the sealed result. The proposer
was not told; it worked from DEV, where the regression shows independently. The
sealed split is nevertheless no longer fully unseen in that one respect.

With that evidence three candidates repaired `broad_intent` at 1.20x to 1.27x cost,
over the 1.15x cap. The owner kept the cap and stopped the experiment. Four of five
holdout checks for `search-v2` remain.

## Addendum: DEV extension and hard budget (2026-11-16)

DEV-only families were added after the split assignment, so the held-out splits and
the sealed ledger are unchanged. Proposers now see a cost profile per harness (model
calls, tool calls, input and output tokens, mean cost and estimated p95 latency per
task) and how latency is estimated. `--budget-usd` stops between rounds when another
round as expensive as the last would exceed the budget; the first version stopped at
80% of the budget and overshot by USD 0.18, so it was replaced.

Two runs, USD 3.15, `NO_CHANGE`. The closest candidate passed DEV (+18.0 pp, cost
1.04x) and failed SELECTION on families whose only matching product is unavailable.
No sealed check was used; four of five remain.

Decision (owner, 2026-11-16): gold labels stay as they are. A matching product is a
correct answer to a request that does not mention availability, whatever its stock
status. The proposer guide states this rule. It was prompted by the SELECTION
diagnosis above, so SELECTION informed the guide once, as a product rule rather than
as cases.

## Addendum: only a service failure gets a second chance (2026-12-26)

The rule above was one-sided. A successful run was kept, and a failed one was drawn again at
every new evaluation, whatever the reason. An agent that crashed sometimes looked better each
time, and it mattered which side of a comparison had been evaluated more often.

A failed run now records its cause:

| Cause | Examples | Runs again |
|:--|:--|:--|
| `agent` | a crash, a refused tool call, the call or cost limit of the run, a request that the provider rejects | no, it is a result |
| `service` | a timeout, a rate limit or an error of the provider, a missing key | yes, once in the same evaluation and again in the next one |
| `spend_cap` | the USD cap of the whole invocation refused a call | yes, in the next evaluation |

- An adapter names a service failure with `service_call()`. `tau-retail-sdk` reads the cause from
  the error result of Claude Code. When Claude Code gives no reason, it is a service failure.
- `hel run` stores its run of a model-backed agent apart from the samples of an evaluation. Before,
  it replaced the first sample of that task.
- A failed run that was saved before 0.2.1 has no cause. It runs again once and then has one.
- A service failure that is still there after the retry counts as a failed run, as before.
- The report shows the failed runs of both sides, how many a service caused and how many runs were
  repeated. It warns when runs of the baseline failed, because that makes the candidate look
  better. The release gate is unchanged: it still allows no failed run of the candidate.
- The limit `max_tool_calls` now counts every call that an agent starts, also one that fails.

### Published results that used the old rule

The old rule kept no trace of a repeated run in the run itself. The records that are left show this:

| Results | What the records show |
|:--|:--|
| Orders v1, v2 and the model tiers; the search experiments above | No saved run failed. The spend ledgers cover 45,909 paid calls of these agents and show no failed call and no retry. They do not cover every call in the saved runs, so for the others a repeat cannot be ruled out. |
| tau-bench variant (P48 to P50) | Each harness was scored once on the held-out tasks, so at most the one retry inside an evaluation could hide a failure. After it, only the P50 harness had a failed run, one of 62. How many retries there were was not recorded. |
| SQL repairs (P47) | The summary does not record failed runs or retries. |

The deterministic studies and BFCL did not use this path. No published number was changed.
