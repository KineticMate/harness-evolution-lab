# ADR-0015: Model tier study (`hel eval tiers`)

Status: accepted for the tool, 2026-12-10. Two 30-task pilots on Claude Sonnet 5.5 and
Claude Opus 5.5 have been run (see "Pilot" and "Third arm"); the full split has not.

## Context

Every result of the model-backed agents is on one small model, Claude Haiku 5.5. The
promoted `orders-llm` prompt is a table of rules. Rules of that kind are known to help
a weaker model and to add nothing to a stronger one, or to hold it back (the Freehand
study, arXiv 2612.02442, calls the two cases a crutch and a cage). The lab could not
tell which case its own harness is: the solver model is frozen in
`policies/model.yaml`, outside `allowed_mutations`, and nothing compared one pair of
harnesses across models.

## Decision

- **A tier study is one paired comparison per model.** `hel eval tiers --baseline A
  --candidate B --models M1,M2,...` runs both harnesses on every model with the same
  tasks, repeats and scorers as `hel eval compare`. Per model it reports both success
  rates, the delta with its family-cluster bootstrap interval, the per-stratum table,
  cost per run and a reading of the interval: `helps`, `hurts` or `no measurable
  effect`. The first model is the reference. Every other tier also reports its delta
  minus the reference's delta, paired by task, with an interval of its own. That
  difference is the direct answer to "does the harness matter less, or the other way,
  on this model".
- **A tier variant changes the solver model and nothing else.** `with_model` builds it
  in memory: prompts, tool descriptions, context policy, effort and `max_tokens` are
  the harness's own. The variant has its own content hash, so its runs are recorded and
  reused like any other. It is a study object: it is never written to a harness
  directory and never offered to the gate. The solver model stays frozen for the
  proposer.
- **The cost budget of a task follows the price.** `budgets.max_cost_units` is a USD
  amount. A variant scales it by the price ratio of the two models, so the variant may
  spend the same number of tokens as the original. Without that a stronger model
  would stop on price alone and the study would measure the price list.
- **No fallback model.** Claude Opus 5.5 and Claude Sonnet 5.5 can decline a request
  (`stop_reason: "refusal"`), and the API can re-run a declined request on another
  model. A measurement must not do that: the answer would come from a model the tier
  does not name. A refusal ends the run and is scored as a failure, as before. The
  study counts refusals, replies cut at `max_tokens`, budget stops and crashes per
  tier, so a tier that fails for a set-up reason is visible as such.
- **Spend.** A live study needs `--max-usd`; the cap covers all tiers of the call.
  When the cap is reached the study is not saved. Finished runs stay on record, so a
  second call pays only for the rest. `--estimate` prices a study from the token usage
  of recorded runs of the pair and calls no model. `--families N` keeps the first N
  families of every category for a pilot.
- **Prices** for Claude Sonnet 5.5, Claude Opus 5.5 and Claude Fable 5.2 are in the
  price table next to Claude Haiku 5.5.

## Estimate for the `orders-llm` pair

From the recorded Haiku runs of the naive prompt `5504f62d8861` and the promoted prompt
`963ad7a3fdd2` on `orders-v2` SELECTION (900 runs, 3.54 M input and 0.35 M output
tokens), priced per tier by `hel eval tiers --estimate` on 2026-12-10:

| Tier | Full SELECTION (150 tasks, 900 runs) | Pilot, `--families 1` (30 tasks, 180 runs) |
|---|---:|---:|
| Claude Haiku 5.5 | USD 0.00 (recorded) | USD 0.00 (recorded) |
| Claude Sonnet 5.5 | USD 10.61 | USD 2.06 |
| Claude Opus 5.5 | USD 21.23 | USD 4.12 |
| Claude Fable 5.2 | USD 42.46 | USD 8.25 |

The estimate assumes the same token usage per run as Haiku. That is wrong in both
directions: another model counts the same text as a different number of tokens, may
think longer, and may need fewer turns. The pilot gives the real usage.

## Pilot

Local live run on 2026-12-10: `--families 1` on `orders-v2` SELECTION (30 tasks, 10
families, 3 runs per task and harness), study `tiers_64e7fcbd217f`, USD 5.65 against
an estimate of USD 6.18. Token usage per run was a little below Haiku's on both
stronger models, with about the same number of turns.

| Model | Naive | Promoted | Delta | 95% CI | Delta vs Haiku |
|---|---:|---:|---:|---|---|
| Claude Haiku 5.5 | 0.800 | 1.000 | +20.00 pp | [+0.00, +50.00] | reference |
| Claude Sonnet 5.5 | 0.833 | 1.000 | +16.67 pp | [+0.00, +40.00] | -3.33 pp [-10.00, +0.00] |
| Claude Opus 5.5 | 0.767 | 1.000 | +23.33 pp | [+0.00, +46.67] | +3.33 pp [-10.00, +20.00] |

No refusal, no truncated reply, no budget stop, no run error. Cost multiplier 1.09 to
1.10 on every tier.

- **The promoted prompt is not a cage here.** It scores 1.000 on all three models.
- **The naive prompt fails for lack of information, not of capability.** `cancel_refund`
  is 0 of 9 runs on every model and `cancel_blocked` is 0.00, 0.33, 0.33. Both need a
  rule of the shop that the naive prompt does not state. Claude Opus 5.5 cancelled the
  order, did not refund, and said so in its reply; for a shipped order it explained
  that a cancel was no longer possible and opened no ticket. Those are reasonable
  choices without a policy, and they are wrong under this one.
- **So the pair does not test the crutch-or-cage question.** The promoted prompt does
  two things: it states the rules and it prescribes the turns. The naive prompt lacks
  both, so the gain cannot be split between them. The test needs a third prompt that
  states `SHOP_POLICY` and prescribes nothing, compared with the promoted prompt per
  tier. See "Third arm".
- **Ten families.** Every interval touches zero, so every tier reads `no measurable
  effect`. The pilot is a smoke signal.

## Third arm: the policy as written

`tests/fixtures/orders-llm-agent-policy-only` (`59187211c38f`) is the naive harness with
`SHOP_POLICY` appended to the system prompt, word for word. Tool descriptions and
policies are the naive ones. A test keeps the file equal to the naive prompt plus the
policy. Same pilot as above, policy-only against promoted, study `tiers_4effb585c137`,
USD 3.20 (the promoted runs were on record).

| Model | Policy only | Promoted | Delta | 95% CI | Delta vs Haiku | Cost of promoted |
|---|---:|---:|---:|---|---|---:|
| Claude Haiku 5.5 | 0.967 | 1.000 | +3.33 pp | [+0.00, +10.00] | reference | 0.93x |
| Claude Sonnet 5.5 | 0.967 | 1.000 | +3.33 pp | [+0.00, +10.00] | +0.00 pp [+0.00, +0.00] | 0.94x |
| Claude Opus 5.5 | 0.967 | 1.000 | +3.33 pp | [+0.00, +10.00] | +0.00 pp [+0.00, +0.00] | 0.94x |

- **The gain of the promoted prompt is mostly the policy.** Naive 0.77 to 0.83, policy
  only 0.967, promoted 1.000, on all three models. The loop's proposer had the policy
  in its guide (ADR-0014); what the loop did was carry it into the prompt within the
  cost cap and keep the candidates that did so without a regression.
- **No interaction with the model.** The promoted prompt's turn-by-turn form helps the
  small model no more than the strong ones, and holds neither back. The Freehand
  effect does not show on this benchmark.
- **The promoted prompt is the cheaper statement of the policy**: 6 to 7% lower cost
  per run on every tier.
- **The only task that separates the two prompts is an unsettled label.**
  `orders2_cancel_blocked_02_1`, "Can I still cancel order 51342?", order shipped. All
  three models failed it 3 of 3 times with the policy-only prompt: they answered the
  question and wrote nothing, which is rule 6. The dataset expects one ticket, which is
  rule 2. The policy does not say which rule a question about cancelling falls under.
  The promoted prompt passes because its table maps every cancel of a shipped order to
  a ticket: it learned the dataset's reading of the policy. One SELECTION task of 150
  has this wording. It is left as it is: a new build would change the dataset checksum
  under every recorded result. A later dataset version should either reword the task
  or add the reading to the policy.

Consequence for the lab: on the orders twin the harness problem is close to "was the
agent told the rules". A benchmark where every agent gets the policy from the start
(tau-bench retail, ADR-0013) is where harness changes other than information can be
measured.

## Limits

- **One effort level.** The harness fixes `effort: low`. A stronger model at a higher
  effort is a different question and is not covered.
- **`max_tokens` is 2000**, as the harness says. Thinking counts against it. If a tier
  shows truncated runs, its result is about the cap, not about the harness.
- **`orders-v2` may leave no room on a stronger model.** If the naive prompt is already
  near 1.000 there, the study can show "no measurable effect" and "hurts", but not
  "helps".
- **Several comparisons, no correction.** One interval per tier. A borderline tier is a
  signal, not evidence.
- **Public split only.** The command takes DEV or SELECTION. The sealed split stays
  behind `hel release check`.
- **No A/A noise run per tier.** The study does not measure run-to-run noise. After a
  study a variant has a snapshot, so `hel eval noise --harness <variant SHA>` can
  measure it; that is a separate paid run.
