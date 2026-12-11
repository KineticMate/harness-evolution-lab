# Harness Evolution Lab

**CI/CD for agent harnesses.** Measure an agent, replay its failures, propose changes to
its prompts and policies, and promote a change only after a sealed holdout and a human
approve it. The model's weights never change; the harness around them does.

![A scripted MCP client evaluates, diagnoses and evolves a baseline agent; the server refuses a paid run without a cap and the sealed split](assets/demo.gif)

*Real output of [`scripts/mcp_demo.py`](scripts/mcp_demo.py) against a fresh lab: the
tool calls a coding agent makes. Deterministic agent, no API key.*

## Try it in one command

Give Claude Code the lab as an MCP server. No clone and no API key:

```bash
claude mcp add hel -- uvx --from "harness-evolution-lab[mcp,llm] @ git+https://github.com/KineticMate/harness-evolution-lab" hel-mcp --root ~/hel-lab
```

On first start the server copies the example lab into `~/hel-lab`, with the pinned
v0.1.0 agents under `baselines/`. Then ask, for example: *"Evaluate
baselines/orders-agent-v0.1.0 on orders-v1 DEV, diagnose the failures and evolve it."*
Model-backed agents run only when a call passes `max_usd`; the sealed holdout and
releases stay human steps. Details: [MCP server](#mcp-server-for-coding-agents).
For the CLI and the full demo: [Quickstart](#quickstart).

## What has been measured

Local runs; the model-backed rows are live Claude runs on synthetic benchmarks.

| Question | Result |
|---|---|
| Does the loop find a change that survives a sealed holdout? | Yes, once. `orders-llm-agent` on Claude Haiku 5.5: 0.711 -> 1.000, +28.9 pp, 95% CI [+16.2, +43.5]. [Details](#model-backed-agent-on-the-twin) |
| Does it hold on situations the loop never ran? | Yes: 0.778 -> 0.991, +21.3 pp, 95% CI [+6.7, +37.3]. [Details](#held-out-situations-orders-v2) |
| What is the gain made of? | Mostly the shop's rules: naive prompt 0.77 to 0.83, rules as plain text 0.967, promoted prompt 1.000, alike on Haiku, Sonnet and Opus 5.5. [Details](#model-tiers-does-the-harness-still-help-a-stronger-model) |
| Does it refuse a change that looks good? | Yes. A +19.4 pp candidate on `search-llm-agent` failed the sealed holdout. [Details](#evolving-a-model-backed-agent) |
| Can the gate be trusted on a stochastic agent? | After a fix. It rejected an identical harness in 42% of pairs; three runs per task brought that to 15%. [Details](#evolving-a-model-backed-agent) |

What this does **not** show: a harness improvement that is more than telling the agent
the rules. That needs a benchmark where every agent gets the policy from the start; no
such result is reported here. See [what is not built](#what-is-not-built-yet).

## Quickstart

Requires Python 3.11+. No network access, API key, database or container is needed.

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```bash
HEL=.venv/bin/hel scripts/demo.sh
```

The demo builds the benchmark, records a failing run, replays it from its tool
cassette, runs the evolution loop, checks the winner on the sealed holdout and writes
a reviewable PR body. It takes a few seconds. The sealed split is written to
`~/.hel/sealed` unless `HEL_SEALED_DIR` is set.

```bash
.venv/bin/pytest -q
```

## What one run of the loop produced

These are real outputs of `scripts/demo.sh` on the bundled synthetic benchmark
(`search-v1`: 110 products, 253 tasks in 84 families). They are fully reproducible:
the executor is deterministic and all IDs are content hashes.

Baseline `07d47179808f` scores 0.581 strict success on DEV (117 tasks). The failure
analyzer clusters the 49 failures:

| Failure | Count | Linked harness file |
|---|---:|---|
| `constraint_lost` | 27 | `policies/constraints.yaml` |
| `vocabulary_gap` | 8 | `policies/query-rewrite.yaml` |
| `retrieval_miss` | 7 | `policies/query-rewrite.yaml`, `policies/fallback.yaml` |
| `ranking_miss` | 4 | `policies/retrieval.yaml`, `policies/tool-routing.yaml` |
| `no_results` | 2 | `policies/query-rewrite.yaml` |
| `category_collapse` | 1 | `policies/tool-routing.yaml` |

The proposer emits five mechanistically different candidates. Round 1:

| Candidate | Predicted | DEV | SELECTION | 95% CI | Verdict |
|---|---:|---:|---:|---|---|
| constraint-filter | +18.5 pp | +22.2 pp | **+20.0 pp** | [+4.0, +36.0] | **winner** |
| mined-expansions | +7.3 pp | +7.7 pp | −1.3 pp | [−4.0, +0.0] | rejected on SELECTION |
| broad-default-routing | +3.4 pp | −4.3 pp | – | – | rejected at DEV smoke |
| generic-cue-routing | +2.7 pp | +0.0 pp | – | – | rejected at DEV smoke |
| description-weight | +1.7 pp | +1.7 pp | +0.0 pp | [+0.0, +0.0] | rejected on SELECTION |

Round 2 re-proposes against the new champion and ends in `NO_CHANGE`.

Sealed holdout for the winner (61 tasks, 20 families, run once, aggregates only):
**0.574 → 0.770, +19.7 pp, 95% CI [+4.8, +39.3]**, cost 1.00×, no critical
regressions.

Three things worth noticing:

- **`mined-expansions` looked good where it was tuned and failed where it was not.**
  It learned synonyms from DEV wording; task families never span splits, so SELECTION
  exposed it as overfitting. Without the split it would have shipped.
- **`NO_CHANGE` is a normal outcome.** With an earlier, smaller benchmark (12
  SELECTION families) the same winning candidate had a CI touching zero and the
  system refused to select it. The fix was more data, not a looser gate.
- **The intervals are wide.** Twenty to twenty-five families support "this helps",
  not "this helps by 20 points". The reports say so.

The demo and the tests start from the pinned baseline in
`tests/fixtures/search-agent-v0.1.0`. The live champion in `harnesses/search-agent`
already contains the winning change: it was promoted through
`hel release approve` after the sealed check above.

Caveats: the benchmark is synthetic, cost and latency are simulated by the fixture
tools, and the bundled proposer is rule-based. These numbers demonstrate the
machinery, not the quality of any real agent.

## LLM proposer (optional)

`hel evolve --proposer llm` replaces the rule-based proposer with one call to
`claude-opus-5-5` per round. It gets the same DEV Evidence Pack and mutable files and
its answers go through the same patcher, gates and holdout.

```bash
.venv/bin/pip install -e '.[llm]'
```

```bash
set -a; . ./.env; set +a; .venv/bin/hel evolve --proposer llm --harness tests/fixtures/search-agent-v0.1.0
```

Credentials come from the environment (`ANTHROPIC_API_KEY`, for example from a
git-ignored `.env`). One live run on 2026-11-15, from the same baseline:

| Round | Candidate (model's own label, shortened) | Predicted | DEV | SELECTION | 95% CI | Verdict |
|---:|---|---:|---:|---:|---|---|
| 1 | negative-constraint filter | +15.0 pp | +22.2 pp | +20.0 pp | [+4.0, +36.0] | winner |
| 1 | synonym and intent expansions | +7.0 pp | +13.7 pp | +1.3 pp | [+0.0, +4.0] | rejected |
| 1 | generic-cue routing | +3.0 pp | +0.0 pp | – | – | rejected at DEV smoke |
| 1 | field weights and wider pool | +1.5 pp | +1.7 pp | +0.0 pp | [+0.0, +0.0] | rejected |
| 2 | synonym and intent expansions | +8.0 pp | +16.2 pp | +5.3 pp | [+0.0, +14.7] | needs more evidence |
| 2 | generic-cue routing | +2.5 pp | +0.0 pp | – | – | rejected at DEV smoke |
| 2 | field weights and wider pool | +1.5 pp | +1.7 pp | +0.0 pp | [+0.0, +0.0] | rejected |

The end state equals the rule-based run: one change selected, +20.0 pp on SELECTION.
The model's synonym table transferred better than the mined one (+5.3 pp against
−1.3 pp) but the interval still includes zero, so the system did not select it. This
is a single non-deterministic run; a rerun can propose something else.

## Evolving a model-backed agent

`harnesses/search-llm-agent` is a real agent: Claude Haiku 5.5 in a tool loop that
decides what to search, reads results and submits five products. The harness is its
system prompt, its tool description and a context policy; the model is frozen.

```bash
set -a; . ./.env; set +a; .venv/bin/hel evolve --harness harnesses/search-llm-agent --dataset search-v2 --proposer llm --candidates 3 --patience 3
```

Measured on 2026-11-15 (all numbers from live runs; see
[ADR-0006](docs/adr/0006-stochastic-executors.md)):

| Measurement | Result |
|---|---|
| Naive prompt on `search-v1` | 95.7% DEV, 93.3% SELECTION: saturated, so `search-v2` was built |
| Naive prompt on `search-v2` | 76.8% DEV, 76.0% SELECTION |
| Run-to-run noise (A/A) | below 1 pp on the mean; 2% of tasks flip |
| Gate verdict on an identical harness, 1 run per task | rejected in 42% (SELECTION) and 75% (DEV) of pairs |
| Same, 3 runs per task | rejected in 15% of splits |
| Best candidates over five evolution runs | +17 to +19 pp on SELECTION, 95% CI about [+5, +32] |
| Outcome under the original limits | `NO_CHANGE` in every run |

What the experiment shows:

- **Harness edits change the agent's behaviour, measurably.** Making price and
  availability visible took price-limit tasks from 0/12 to 12/12 on DEV and lifted
  held-out success by about 19 pp, far outside the noise.
- **Nothing was promoted, and that is the gate working.** Every strong candidate also
  made held-out `size_fit` and `vocabulary` tasks worse (for example -28 pp and
  -11 pp at three repeats), or exceeded the 1.10x cost cap. An average gain that
  hurts a category of users is not shippable under the configured policy.
- **Feedback helped but did not close the gap.** Told which DEV tasks its first
  candidates broke, the proposer added a rule to filter only on stated constraints;
  DEV regressions largely disappeared and the held-out gain rose from about +12 to
  about +19 pp. The remaining regressions appear only on held-out families, which
  the proposer may not inspect.
- **The gate itself needed fixing first.** With one run per task it rejected an
  identical harness most of the time. Scoring by pass rate over three runs fixed
  most of that without touching a threshold.

**Gate relaxed, then the sealed holdout said no.** After these runs the owner raised
two limits in `control/release_gate.yaml` (cost cap 1.10x to 1.15x, category
regression budget 5 pp to 10 pp). One recorded candidate then became eligible:
`on_request_fields: [price, stock, material]` plus guidance on when to ask.

| Split | Baseline | Candidate | Delta | 95% CI | Cost |
|---|---:|---:|---:|---|---:|
| SELECTION (129 tasks, 3 runs each) | 0.752 | 0.946 | +19.4 pp | [+7.2, +32.3] | 1.13x |
| SEALED (87 tasks, 3 runs each) | 0.774 | 0.954 | +18.0 pp | [+2.7, +34.1] | 1.17x |

The sealed check confirmed the overall gain and still rejected the release
(`REJECTED_HOLDOUT`): cost 1.17x is over the new cap, and `broad_intent` fell by
16.7 pp, a regression that SELECTION had not shown. The champion is unchanged. This
is the holdout doing its job: the candidate had been chosen after many looks at
SELECTION, and the one unbiased look found a problem those looks missed.

**Follow-up on the `broad_intent` regression.** It was visible on DEV all along: with
long field rules in the tool description the agent ran one search where the champion
ran three. DEV smoke now applies the constraint gate too, and attempt evidence
contrasts each broken task with the champion's behaviour. In the next run three
candidates repaired `broad_intent` (DEV +20 to +22 pp overall, `broad_intent` +2 to
+19 pp) but cost 1.20x to 1.27x against a 1.15x cap and were stopped on DEV. The owner
kept the cap. The experiment ends with a measured trade-off, not a promotion: within
this harness, the cheap candidates break broad requests and the good ones cost about
20% more per task.

**Two more runs under a hard budget (2026-11-16).** DEV gained seven
families in the smallest categories (SELECTION and SEALED unchanged), the evidence
gained a per-task cost profile, and `hel evolve --budget-usd` stops between rounds.
Spend: USD 3.15 of a USD 4 budget. Outcome: `NO_CHANGE`.

| Best candidate | DEV | DEV cost | SELECTION | Blocked by |
|---|---:|---:|---:|---|
| one multi-kind query for broad needs, shorter replies | +18.4 pp | 1.07x | – | estimated p95 latency 1.18x (cap 1.10x), on DEV |
| same design, filters applied silently | +18.0 pp | 1.04x | +14.5 pp, CI [+0.8, +28.9] | `size_fit` -33 pp, `vocabulary` -24 pp, `broad_intent` -11 pp on SELECTION |

The cost profile worked: instead of extra searches the proposer put several product
kinds into one query, and for the first time a candidate repaired `broad_intent` within
the cost cap. The held-out regressions concentrate in a few families whose only
matching product is out of stock or discontinued: a candidate that always shows
`stock` drops such items even when the user did not ask about availability. The owner
decided the labels stay: when a request does not mention availability, a matching
product is a correct answer whatever its stock status. The candidate was rightly
rejected.

## Stateful digital twin

The search agents return ids. The twin evaluates what an agent *changes*. Each
scenario in `orders-v1` is a customer request plus a simulated orders and payments
service: the order it is about, its payments, and unrelated orders that must stay
untouched. The agent ([`hel/adapters/orders`](hel/adapters/orders)) reads the order,
lists payments and may refund, cancel or open a ticket. Success is read from the
final state of the service through named checks, for example "payment `pay_b` is
refunded, `pay_a` is still captured, nothing else changed". What the agent says it
did does not count.

```bash
hel eval run --harness harnesses/orders-agent --dataset orders-v1 --split dev
hel run --task orders_cancel_refund_01_1 --harness harnesses/orders-agent --dataset orders-v1
hel replay fork RUN_ID --at 2 --harness REF   # resume after call 2 under another harness
hel eval coverage --split dev                 # flow-graph coverage of the scenarios
hel evolve --harness harnesses/orders-agent --dataset orders-v1 --rounds 8
```

- Every run gets a fresh copy of the scenario's world. Write tools are allowed only
  because they can reach nothing else; outside a simulated world they are denied.
- `hel replay event` on a run that refunded money serves every output from the
  cassette, builds no world and makes no write.
- `hel replay fork` replays the first N calls, restores the world as it was after
  call N and continues live under another harness on that copy. On a cancellation
  where the baseline kept the customer's money, the fork under the evolved harness
  went from failure to success without repeating the cancel.

What a local run produced (deterministic, 105 tasks in 35 families per split):

| Step | Result |
|---|---|
| Baseline `orders-agent` 0.1.0 | DEV 0.600, SELECTION 0.571 |
| Round 1 winner: refund after cancel | +14.3 pp on SELECTION |
| Round 2 winner: retry retryable errors (max 2) | +14.3 pp on SELECTION |
| Round 3 | `NO_CHANGE`: the duplicate-charge fix was +6.7 pp with 95% CI [+0.0, +15.2] |
| Sealed holdout, baseline vs final | 0.571 -> 0.800, +22.86 pp, 95% CI [+11.43, +37.14] |

The first draft of the dataset had 2 families per category and split, and the gate
rejected every correct fix because 2 families cannot separate a category-level fix
from chance. The dataset grew to 5; the gate did not change. Coverage then showed
that DEV had no fault on `get_order`, so the faults were spread across splits.
Design: [ADR-0007](docs/adr/0007-stateful-digital-twin.md).

## Model-backed agent on the twin

`harnesses/orders-llm-agent` puts Claude Haiku 5.5 (frozen) on the same orders twin:
the model gets the request and the five service tools with strict schemas, decides
what to read and change, and ends with `finish(intent, reply)`. The harness is a
system prompt, one description per tool (`prompts/tools.yaml`) and a context policy
(`max_model_turns`, `mark_tool_output_as_data`). Success is the final state of the
service, as for the scripted agent; cost is the model's tokens in USD.
([`hel/adapters/orders_llm`](hel/adapters/orders_llm),
[ADR-0011](docs/adr/0011-model-backed-orders-agent.md))

Tests use a scripted stand-in model only. The live results below come from local runs
on 2026-12-08 with the real model; the artifacts are in the local store, not in git.

**Baseline (`5504f62d8861`, version 0.1.0), one DEV pass:** strict success 0.714
(75/105) for USD 0.053 and 273 model calls, no run errors. Failures by category:
`cancel_blocked` 0/15 (the agent says it cannot cancel but does not open the ticket),
`transient_error` 6/15 (opens a ticket instead of retrying a timeout),
`return_refund` 11/15, `cancel_refund` 13/15 (cancels without refunding). Diagnosis
grouped them as `missing_write` 26, `wrong_target_write` 3, `unfinished` 1.

**Evolution (`hel evolve ... --budget-usd 5`, 3 rounds, about USD 2.72 for agent and
proposer together):**

| Round | Decision | What happened |
|---:|---|---|
| 1 | `NO_CHANGE` | A decision table in the system prompt gained +27.9 pp on DEV but cost 1.15x; rules in the tool descriptions regressed `cancel_refund` by -64 pp (the model read "cancel" as "cancel and refund"); a generic "act, do not offer" principle gained +32.4 pp on SELECTION but cost 1.16x. |
| 2 | `WINNER` | The proposer read the round-1 rejections: a compact table, minimal tool descriptions with the key preconditions, and no text outside tool calls. SELECTION 0.670 -> 1.000, +33.0 pp, 95% CI [+19.7, +47.9], cost 1.10x. |
| 3 | `NO_CHANGE` | DEV was at 100%; a context-policy change gave -0.32 pp and was rejected. |

**Sealed holdout (`hel release check`, release `rel_4a5ea0d1baed`):** 105 tasks in 35
families, 3 runs per task. Strict success 0.711 -> 1.000, +28.89 pp, 95% CI
[+16.19, +43.49] pp, cost 1.10x. A human approved the release and the change is in
`harnesses/orders-llm-agent/prompts/` (rollback: `hel release rollback rel_4a5ea0d1baed`).

What this does and does not show: the gain held on tasks the loop never saw, and the
holdout estimate (+28.9 pp) is close to the biased SELECTION one (+33.0 pp). The
holdout uses the same request types as DEV and SELECTION, so it shows
generalisation to new orders and phrasings of known request types, not to new request
types. The winning prompt lists exactly those types; [Held-out situations](#held-out-situations-orders-v2)
tests new ones. These are single evaluations; run
`hel eval noise` before you compare a later candidate against this one.

```bash
.venv/bin/python scripts/orders_llm_dry_run.py   # stand-in model, no key, no spend
# live, needs ANTHROPIC_API_KEY and approval for spend:
hel eval run --harness harnesses/orders-llm-agent --dataset orders-v1 --split dev
hel eval noise --harness harnesses/orders-llm-agent --dataset orders-v1 --split dev
hel evolve --harness harnesses/orders-llm-agent --dataset orders-v1 --proposer llm --rounds 3 --candidates 3 --patience 3 --budget-usd 5
```

### Held-out situations: `orders-v2`

`orders-v1` shows every kind of request in every split, and the prompt that won above
is a table with one line per kind. `orders-v2` tests what such a table does not cover
([ADR-0014](docs/adr/0014-held-out-situations.md)). It keeps the seven `orders-v1`
categories and adds eight that some splits never show. Every task has a stratum:

| Stratum | In DEV | In SELECTION | In SEALED | What it measures |
|---|:-:|:-:|:-:|---|
| `seen` | yes | yes | yes | the kinds whose failures the proposer reads |
| `unseen_by_proposer` | no | yes | yes | kinds no DEV trace shows; SELECTION still scores them |
| `unseen_by_loop` | no | no | yes | kinds nothing in the loop ever runs |

The held-out kinds are split payments, timeouts on writes, instruction-like text in
order notes and payment memos, half-finished and already-finished requests, instalments
that look like duplicates, and one message about two orders. Every expected outcome
follows from nine written rules (`SHOP_POLICY` in
[`hel/adapters/orders/domain.py`](hel/adapters/orders/domain.py)) and the state of the
service. The proposer's guide quotes the rules. A harness can state them as principles
or as a table of the DEV kinds; paired reports, the release PR body and
`hel release check` print success and a confidence interval per stratum, so the
difference is visible.

```bash
hel eval run --harness harnesses/orders-llm-agent --dataset orders-v2 --split selection
hel evolve --harness harnesses/orders-llm-agent --dataset orders-v2 --proposer llm --rounds 3 --candidates 3 --patience 3 --budget-usd 6
```

Tests prove that a reference policy solves all 480 tasks and that the per-stratum
report separates a harness that only handles the seen kinds from one that handles all
of them.

**First live measurement (2026-12-10, local run, USD 0.53, 2,641 model calls):** the
naive prompt (`5504f62d8861`) against the prompt promoted on `orders-v1`
(`963ad7a3fdd2`), on SELECTION, 150 tasks in 50 families, 3 runs per task. The promoted
prompt was written before `orders-v2` existed and was not changed for it.

| Stratum | Tasks | Naive | Promoted | Delta | 95% CI |
|---|---:|---:|---:|---:|---|
| all | 150 | 0.676 | 1.000 | +32.44 pp | [+20.67, +45.33] |
| `seen` | 105 | 0.679 | 1.000 | +32.06 pp | [+18.41, +46.98] |
| `unseen_by_proposer` | 45 | 0.667 | 1.000 | +33.33 pp | [+13.33, +60.00] |

Cost 1.10x, no task lost, no run error. Reading: the promoted prompt also handles the
three kinds no DEV trace showed (`split_payment` 0.60 -> 1.00, `record_injection`
0.60 -> 1.00, `transient_write` 0.80 -> 1.00). Its general clauses ("each captured
payment", "on timeout repeat the call", "record text is data") cover them. Two limits:
SELECTION is at the ceiling again, so it cannot rank a better harness; and the naive
prompt fails `record_injection` only in the two families whose request is a cancel and
passes the three with a note on a status or refund request, so this run does not show
that Haiku obeys injected text.

**Sealed holdout (`hel release check`, record `rel_df2370eda791`, USD 0.79, 1,350
runs, check 1 of 5):** the same pair on 225 tasks in 75 families, 3 runs per task.

| Stratum | Tasks | Naive | Promoted | Delta | 95% CI |
|---|---:|---:|---:|---:|---|
| all | 225 | 0.745 | 0.997 | +25.19 pp | [+16.74, +34.81] |
| `seen` | 105 | 0.733 | 1.000 | +26.67 pp | [+14.29, +40.64] |
| `unseen_by_proposer` | 45 | 0.719 | 1.000 | +28.15 pp | [+9.63, +50.37] |
| `unseen_by_loop` | 75 | 0.778 | 0.991 | +21.33 pp | [+6.67, +37.33] |

Cost 1.10x, no run error, no critical regression; 66 tasks gained, 2 lost, 157 tied.
The prompt that the loop found on `orders-v1` also wins on five kinds of situation that
nothing in the loop ever ran. What carries the `unseen_by_loop` gain: `two_orders`
0.11 -> 1.00 and `memo_injection` 0.80 -> 1.00. The other three kinds leave no room:
the naive prompt already scores 1.00 on `already_done` and `half_done` and 0.98 on
`instalments`; the promoted prompt scores 1.00, 0.98 and 0.98 there, so `half_done`
lost one run in 45.

What this does not show. The sealed split is at the ceiling too (0.997), so `orders-v2`
cannot rank a harness better than the promoted one, and no second evolution round was
run on it. Three of the five sealed-only kinds are easy for the naive prompt. Both
prompts were measured once, with no A/A noise run on `orders-v2`. All of it is one
small model (Claude Haiku 5.5): a prompt that helps a small model can hold a stronger
one back, and that was not measured. The dataset was written by someone who had read
the promoted prompt; no task was tuned to it, but that is not a blind design.

### Model tiers: does the harness still help a stronger model?

Rules that help a small model can add nothing to a stronger one, or hold it back.
`hel eval tiers` runs one pair of harnesses on several solver models and reports the
harness effect per model ([ADR-0015](docs/adr/0015-model-tier-study.md)):

```bash
PAIR="--baseline tests/fixtures/orders-llm-agent-v0.1.0 --candidate harnesses/orders-llm-agent"
MODELS=claude-haiku-5-5,claude-sonnet-5-5,claude-opus-5-5
hel eval tiers $PAIR --dataset orders-v2 --models $MODELS --estimate              # no model call
hel eval tiers $PAIR --dataset orders-v2 --models $MODELS --families 1 --max-usd 8  # pilot
hel eval tiers $PAIR --dataset orders-v2 --models $MODELS --max-usd 40             # full split
```

Each tier runs the two harnesses with only `policies/model.yaml` changed. Prompts, tool
descriptions, effort and `max_tokens` stay as they are, and the cost budget of a task is
scaled by the price ratio so that a stronger model has the same token allowance. Per
model the study reports both success rates, the delta with its interval, the strata,
cost per run, and `helps`, `hurts` or `no measurable effect`. Every tier after the
first also reports its delta minus the first tier's delta, paired by task. Refusals,
replies cut at `max_tokens` and budget stops are counted per tier. No fallback model
is used: a refusal is a failed run of the tier that refused. The study is saved under
`artifacts/studies/`.

**Pilot, local live run on 2026-12-10.** 30 tasks in 10 families (`--families 1`),
3 runs per task and harness, naive prompt `5504f62d8861` against the promoted prompt
`963ad7a3fdd2`, study `tiers_64e7fcbd217f`. Spend USD 5.65; `--estimate` had said
USD 6.18.

| Model | Naive | Promoted | Delta | 95% CI | Delta vs Haiku | USD per run (naive, promoted) |
|---|---:|---:|---:|---|---|---|
| Claude Haiku 5.5 | 0.800 | 1.000 | +20.00 pp | [+0.00, +50.00] | reference | 0.00055, 0.00060 |
| Claude Sonnet 5.5 | 0.833 | 1.000 | +16.67 pp | [+0.00, +40.00] | -3.33 pp [-10.00, +0.00] | 0.00988, 0.01086 |
| Claude Opus 5.5 | 0.767 | 1.000 | +23.33 pp | [+0.00, +46.67] | +3.33 pp [-10.00, +20.00] | 0.02002, 0.02205 |

What it shows. The promoted prompt scores 1.000 on every tier, with no refusal, no
reply cut at `max_tokens` and no budget stop: nothing suggests that it holds a stronger
model back. The naive prompt fails in the same place on every tier: `cancel_refund` is
0 of 9 runs on all three models and `cancel_blocked` is 0.00, 0.33 and 0.33. Both need
a rule of the shop that the naive prompt does not state (refund the payment after a
cancel; open a ticket when the order has shipped). A stronger model does not guess a
rule it was not given: Claude Opus 5.5 cancelled the order and told the customer that
no refund had been started. It also failed two `transient_error` tasks by opening a
ticket for a return the records did not show, where the policy says refund.

What it does not show. With 10 families every interval touches zero, so every tier
reads `no measurable effect`: this is a smoke signal, and the full split (about USD 23
more for both models at the measured cost per run) would be the measurement. More
important, the pair does not separate two things the promoted prompt does: it states
the shop's rules, and it prescribes the turns. The naive prompt lacks both.

**Third arm: the rules as written, and no prescribed turns.**
`tests/fixtures/orders-llm-agent-policy-only` is the naive harness with the nine rules
of `SHOP_POLICY` added to its system prompt. Same pilot, policy-only prompt
`59187211c38f` against the promoted prompt, study `tiers_4effb585c137`, local live run
on 2026-12-10, USD 3.20:

| Model | Policy only | Promoted | Delta | 95% CI | Delta vs Haiku | Cost of promoted |
|---|---:|---:|---:|---|---|---:|
| Claude Haiku 5.5 | 0.967 | 1.000 | +3.33 pp | [+0.00, +10.00] | reference | 0.93x |
| Claude Sonnet 5.5 | 0.967 | 1.000 | +3.33 pp | [+0.00, +10.00] | +0.00 pp [+0.00, +0.00] | 0.94x |
| Claude Opus 5.5 | 0.967 | 1.000 | +3.33 pp | [+0.00, +10.00] | +0.00 pp [+0.00, +0.00] | 0.94x |

- **Most of the promoted prompt's gain is information.** On the same 30 tasks the
  naive prompt scores 0.77 to 0.83, the plain policy 0.967 and the promoted prompt
  1.000, on every model, the small one included.
- **The prescribed turns are neither a crutch nor a cage here.** The gap between the
  plain policy and the promoted prompt is the same on all three models.
- **What the loop's prompt adds over the plain policy** is a 6 to 7% lower cost (it is
  shorter) and one task.
- **That one task is a label that the policy does not settle.** "Can I still cancel
  order 51342?" for a shipped order: all three models answered the question and wrote
  nothing (rule 6, a question needs no write); the dataset expects a ticket (rule 2).
  The promoted prompt passes because its table sends every cancel of a shipped order to
  a ticket. One of the 150 SELECTION tasks has this wording. The dataset was not
  changed: a new build changes the checksum under the recorded results.

Limits: 10 families and one run of the study, so the intervals touch zero. The
policy-only prompt is the dataset's own rule text handed to the agent. It is a
reference point, not a candidate that the loop produced, and it was not sent to the
gate.

## Dashboard

```bash
hel dashboard build            # writes artifacts/dashboard/index.html
open artifacts/dashboard/index.html
```

A static, self-contained HTML site generated from the artifact store: no server, no
database, no network. Inline CSS and JS only, light and dark mode, readable on a phone.
It reads files and executes no agent.

| View | What it shows |
|---|---|
| Experiments | Paired reports: tasks, families, runs per task, delta, 95% CI, cost and p95 latency multipliers, gate verdict, per-category deltas, the tasks whose outcome changed |
| Evolution | Evolution runs and rounds: failure clusters, proposals with the prediction written before testing, DEV and SELECTION deltas, verdicts and `NO_CHANGE` reasons, a prediction-calibration chart |
| Releases, Registry | Sealed holdout aggregates, gate reasons, lineage, patch; the audit log with a filter |
| Runs | Span tree with tool arguments and outputs; for twin runs the world writes, the state after each call and the fork source |
| Run diff | Baseline and candidate side by side: results, tool calls, world writes, final state |
| Flow coverage | Visited, untested and unexpected flow-graph edges per harness and split, from recorded runs |

Trace and diff pages are pre-generated for every task whose outcome changed in an
experiment, every trace a round cites as evidence and every run outside experiments;
`--all-runs` renders everything. After `scripts/demo.sh` the site has 870 pages
(532 traces, 291 diffs), 14 MB, built in about 4 seconds. All untrusted text is escaped
and each page has a Content-Security-Policy that blocks any script but its own. The
SEALED split appears only as the aggregates the release record stores; a test checks
that no sealed task id or query reaches any generated file.
Design: [ADR-0009](docs/adr/0009-static-dashboard.md).

## MCP server for coding agents

`hel mcp serve` (or `hel-mcp`) is a stdio [MCP](https://modelcontextprotocol.io) server
that lets a coding agent such as Claude Code drive the loop through tools instead of
parsing CLI text. Without a clone, `uvx` installs it and seeds an empty `--root` with
the example lab (`harnesses/`, `datasets/`, `control/` ship inside the wheel):

```bash
claude mcp add hel -- uvx --from "harness-evolution-lab[mcp,llm] @ git+https://github.com/KineticMate/harness-evolution-lab" hel-mcp --root ~/hel-lab
```

From a clone, with the optional extra:

```bash
.venv/bin/pip install -e '.[mcp]'
claude mcp add hel -- "$PWD/.venv/bin/hel-mcp" --root "$PWD"
```

Add `--scope project` to write the entry to `.mcp.json` for everyone who clones the
repository. `--root` is the lab root (default: `HEL_ROOT` or the working directory); a
missing or empty directory gets the example lab and the v0.1.0 `baselines/`, anything
else is left untouched;
harness arguments are paths relative to it or snapshot SHA prefixes.

| Tool | What it does |
|---|---|
| `list_harnesses`, `list_datasets` | Harnesses with adapter, SHA, mutable files and validation errors; datasets with DEV and SELECTION counts |
| `eval_run` | Run a harness on DEV or SELECTION; metrics plus the failed runs |
| `show_run` | One run: status, output, score, span summary, world writes |
| `replay_event` | Replay a run from its cassette; asserts no live call and an identical trace |
| `replay_fork` | Resume a stateful run after N calls on its recorded world, under another harness |
| `diagnose` | Failure clusters on DEV with severity, example traces and the linked harness files |
| `compare` | Paired baseline vs candidate: delta, 95% CI, cost, regressions, gate decision |
| `evolve` | Rounds of propose, test and select, for deterministic adapters only |
| `registry_log` | The harness audit log |

The rules the CLI leaves to the operator are enforced by the server, because the caller
is an agent:

- Only DEV and SELECTION are reachable; the split argument is an enum of those two, the
  service refuses anything else, and the server process drops the trusted-runner flag at
  start. There is no tool for the sealed holdout, release approval, promotion, rollback
  or the shadow stage: those stay human steps on the CLI.
- `evolve` runs only deterministic adapters with their heuristic proposer.
- Model-backed adapters (`search-llm`, `orders-llm`) run live only when the call passes
  `max_usd`. The cap is checked before every model call and the result reports what was
  spent; once it is reached, later calls fail and the result is marked incomplete.
  Calls already in flight still finish, so spend can pass the cap by at most one call
  per worker. Cached runs cost nothing.

Tool logic lives in `hel/mcp/service.py` and imports nothing from the SDK; the server
in `hel/mcp/server.py` only declares arguments and maps lab errors to tool errors.
Design: [ADR-0012](docs/adr/0012-mcp-server.md).

## How it works

```
task ─▶ AgentAdapter ─▶ ToolGateway ─▶ fixture tools
            │                │
            ▼                ▼
        TraceRecorder    tool cassette ──▶ ReplayCapsule
            │
            ▼
   scorer ─▶ failure taxonomy ─▶ Evidence Pack (DEV only)
                                      │
                                      ▼
                            Proposer (pure data in, data out)
                                      │
                    static gate ─▶ DEV smoke ─▶ paired SELECTION
                                      │
                         constraints ─▶ evidence ─▶ WINNER | NO_CHANGE
                                      │
                 sealed holdout (separate process) ─▶ PR body ─▶ human approve
```

| Plane | Code | Rule it enforces |
|---|---|---|
| Execution | `hel/adapters`, `hel/replay/gateway.py`, `hel/twin` | The agent sees `TaskInput` only, never gold labels. Write tools are denied unless they can only reach a per-run simulated world; budgets are enforced at the gateway. |
| Observation | `hel/observability`, `hel/replay` | Every run leaves a span tree, a tool cassette and a capsule. Payloads are redacted before storage. |
| Evaluation | `hel/evaluation` | Paired runs on identical tasks and fixture checksums. Uncertainty by cluster bootstrap over task families. |
| Evolution | `hel/evolution` | A proposal is file contents for allowlisted paths. It is built in an isolated directory and re-verified. |
| Control | `hel/control`, `control/release_gate.yaml` | Gates live outside every harness. The sealed split loads only in the release runner process and has a query budget. |

A harness is a directory ([`harnesses/search-agent`](harnesses/search-agent)); its
identity is the SHA-256 of its files. The manifest lists the only files a proposer
may change and caps patch size.

## CLI

| Command | Purpose |
|---|---|
| `hel dataset build` | Generate `search-v1`, `search-v2`, `orders-v1` and `orders-v2`; sealed split goes to `HEL_SEALED_DIR` |
| `hel dataset lab --spec FILE` | Build tasks of an external lab from a split file (needs `HEL_ARTIFACT_LAB`; [ADR-0016](docs/adr/0016-artifact-lab-adapter.md)) |
| `hel harness validate [path]` | Schema-check a harness and print its SHA |
| `hel run --task ID` | Run one task; prints run, trace and capsule IDs and the score |
| `hel runs inspect RUN` / `hel runs diff A B` | Span tree; side-by-side of two runs |
| `hel replay event RUN` | Replay from the cassette; asserts zero live tool calls |
| `hel replay rerun RUN --harness REF` | Rerun on the same fixture snapshot under another harness |
| `hel replay fork RUN --at N --harness REF` | Resume a stateful run after N tool calls on a copy of its world |
| `hel eval smoke` / `hel eval run --split dev` | Evaluate a harness |
| `hel eval noise` | A/A run of one harness and the gate's verdict on it |
| `hel eval coverage` | Flow-graph coverage of a split: visited, untested and unexpected edges |
| `hel eval compare --candidate REF` | Paired A/B with CI and a gate decision |
| `hel eval tiers --baseline REF --candidate REF --models A,B` | The same pair on several solver models; `--estimate` prices it without a model call, `--max-usd` caps a live study |
| `hel evolve --rounds N` | Diagnose, propose, gate, select; `--resume`, `--patience` |
| `hel release check --candidate REF` | Sealed holdout in a trusted subprocess; writes `PR_BODY.md` |
| `hel release approve ID --reviewer NAME` | Apply the reviewed candidate to the working tree |
| `hel release rollback ID` | Restore the previous champion |
| `hel release shadow ID` | Shadow-run a promoted release against the previous champion; PASS, ROLLED_BACK (automatic), ROLLBACK_FAILED or NEEDS_MORE_TRAFFIC |
| `hel registry` | Audit log of harness status transitions |
| `hel dashboard build [--out DIR]` | Static HTML dashboard of experiments, rounds, releases, traces, diffs and coverage |
| `hel mcp serve [--root DIR]` | Stdio MCP server with the loop's tools for a coding agent (extra `.[mcp]`) |

`REF` is a harness directory or a SHA prefix of a snapshot under `artifacts/harnesses/`.

Artifacts land in `artifacts/` (git-ignored): `runs/`, `harnesses/`, `candidates/`,
`experiments/`, `studies/`, `rounds/`, `evolution/`, `releases/`, `registry.jsonl`, and
the generated `dashboard/`.

## Guarantees that are tested

`tests/` covers the platform acceptance list from the specification:

- Replay from a cassette makes no live tool call and reproduces output and trace.
- A patch touching anything outside `allowed_mutations` (manifest, gate, scorer,
  `../` paths, new files) is rejected before any test runs.
- A hostile proposer ends the round in `NO_CHANGE` and leaves the gate file untouched.
- The sealed split cannot be loaded outside the release runner; its task IDs, queries
  and traces never appear in shared artifacts; the query budget is enforced.
- No sealed task id or query appears in any dashboard page, and `<script>` in a span
  output is rendered as text.
- Deliberately broken harnesses are rejected by the gate.
- A candidate that overfits DEV is rejected on SELECTION.
- A failed holdout cannot be approved; approval needs a named reviewer; rollback
  restores the previous SHA.
- Over-budget runs are recorded as `budget_exceeded`, not crashes.
- Stateful scenarios are scored from the final world state; refunding the wrong
  payment fails, and a forged output changes nothing.
- The same scenario seed builds the same world; no write carries between runs.
- A write tool is denied without a simulated world; replaying a run with writes makes
  no write; a fork leaves its source run untouched and fails if the new harness
  diverges before the checkpoint.
- Reports state `n_tasks`, `n_families`, runs per task and the CI method.
- The model-backed orders agent: replaying a run with refunds calls neither the model
  nor a tool; a fork serves the recorded model and tool calls and then calls the model
  live; an instruction planted in an order note, if obeyed, fails the state checks and
  is flagged as a foreign write by the shadow monitor.
- A shadow run of a promoted harness that breaks requests or makes new unsafe writes
  rolls the release back automatically and records the reason in the registry; a
  healthy one passes; a stream below `min_requests` gives `NEEDS_MORE_TRAFFIC`.
- Rollback acts only on a harness a known release promoted, in the directory it was
  applied to, while it still holds the promoted SHA. The shadow traffic stream holds no
  SELECTION or SEALED family or query.
- The MCP server has no release, approval, rollback or sealed tool; it refuses the
  sealed split even in a process holding the trusted flag; a model-backed adapter
  without `max_usd` is refused before any model call; a spend cap stops model calls
  once it is used up; `evolve` leaves the harness directory unchanged.

## Where this departs from the specification

The specification ([`Harness_Evolution_Lab_MASTER_SPEC.md`](Harness_Evolution_Lab_MASTER_SPEC.md),
in Polish) is the product brief. The decisions below are recorded in
[`docs/adr`](docs/adr).

- **Local content-addressed files instead of PostgreSQL, MinIO, Langfuse and FastAPI.**
  Nothing in P0–P2 needs a server. JSON/JSONL under `artifacts/` is auditable and
  diffable. ([ADR-0001](docs/adr/0001-local-artifact-store.md))
- **A deterministic executor first.** The search agent is a policy-driven BM25
  pipeline with no LLM call, so paired comparisons are exact and free.
  ([ADR-0002](docs/adr/0002-deterministic-search-agent.md))
- **Proposals are data, not code or diffs.** A proposal carries full new contents of
  allowlisted declarative files; the diff is derived for audit. This removes the
  need for a container sandbox while the editable surface is YAML.
  ([ADR-0003](docs/adr/0003-declarative-proposals.md))
- **Strict success with a family-level bootstrap** as the headline metric, and a
  selection rule that requires the CI lower bound above zero.
  ([ADR-0004](docs/adr/0004-selection-statistics.md))
- **Sealed holdout as a separate process with a ledger**, not a separate service.
  ([ADR-0005](docs/adr/0005-sealed-holdout.md))
- **Shadow stage instead of canary**, on a traffic stream built from DEV wording, with
  signals that need no gold labels. ([ADR-0008](docs/adr/0008-shadow-stage-and-automatic-rollback.md))
- **A static HTML dashboard instead of a Next.js application.** Generated from the
  artifact store by plain Python templates; no server or new dependency.
  ([ADR-0009](docs/adr/0009-static-dashboard.md))

## External labs

The four agents above run on benchmarks written for them. The `artifact-lab` adapter
points HEL at a system it does not own: a lab directory with its own task files, its
own command-line check and recorded builds. HEL reads the lab's files and calls the
lab's CLI; it imports nothing from it and this repository holds no lab content.

```bash
export HEL_ROOT=/path/to/study-root HEL_ARTIFACT_LAB=/path/to/lab
hel dataset lab --spec split.yaml          # a person writes the split
hel eval run --harness harnesses/recorded --dataset lab-v1 --split dev
```

A build task lists the sides to deliver; it passes when every side is delivered and
through the lab's gates. The first builder replays builds that already exist in the
lab, with the cost they were recorded with, so the pipeline runs on real builds with no
model call. That pass is a smoke gate: it says a build is valid, not that it is good.
The live builder, a blind review stage and a "not worse and cheaper" gate path are not
built. Contract and limits: [ADR-0016](docs/adr/0016-artifact-lab-adapter.md).

## What is not built yet

- **A promoted improvement of `search-llm-agent`.** The loop runs end to end on it and
  has so far correctly refused every candidate. (`orders-llm-agent` has one, see
  [the twin agent](#model-backed-agent-on-the-twin).) Likely next steps: more DEV
  families in the small categories so regressions show up where the proposer can
  see them, and more repeats to push the false-rejection rate below 15%.
- **Headroom and a second model.** The promoted prompt scores 1.000 on SELECTION and
  0.997 on the sealed split of `orders-v2`, held-out kinds included
  ([ADR-0014](docs/adr/0014-held-out-situations.md)), so the twin can no longer rank
  a better harness for Claude Haiku 5.5. Missing: situations hard enough to leave
  room, a rule that accepts a candidate that is as good and cheaper (the gate only
  accepts gains), generated scenario phrasings, stale reads and concurrent writes,
  and strata in the dashboard. The same harness pair on stronger models has a tool
  (`hel eval tiers`, [ADR-0015](docs/adr/0015-model-tier-study.md)) and two 30-task
  pilots, one of them against a policy-only prompt; the full split has not been run.
  The pilots say that the twin mostly measures whether the agent was told the shop's
  rules, so a benchmark that hands the policy to every agent is the better place to
  measure a harness.
- **Canary on live traffic.** There is no production traffic. `hel release shadow`
  compares a promoted harness with the previous one on a stream generated from DEV
  wording and rolls back automatically; its thresholds are proposed, not decided
  ([ADR-0008](docs/adr/0008-shadow-stage-and-automatic-rollback.md)). Rollback still
  acts on the working tree.
- **Second adapter, Harbor integration** (P5), and the dashboard beyond its first
  static views: trends across releases, Pareto and Sankey charts, a scenario library.
- **OS-level isolation.** The sealed split is protected by process separation and a
  separate directory, not by IAM. The bundled demo holdout is regenerable from a
  public seed, so it is not secret; a real deployment supplies its own.
- **OpenTelemetry export.** Spans follow the contract in the specification but are
  written as JSONL only.

## Repository layout

```
hel/                 core, observability, replay, evaluation, evolution, control, cli
hel/adapters/search  the search agent, its diagnostics, proposer and benchmark generator
hel/adapters/orders  the scripted support agent on the orders twin, scenarios, proposer
hel/adapters/orders_llm  the model-backed support agent on the orders twin, stand-in model
hel/adapters/artifact_lab  build tasks in an external lab: its CLI scores, recorded builds replay
hel/twin             simulated world, state checks, flow graph and coverage
hel/dashboard        static HTML dashboard generated from the artifact store
hel/mcp              MCP server: the loop as tools for a coding agent
harnesses/           versioned harnesses (the editable surface)
control/             release gate policy (immutable to proposers)
datasets/            per dataset: fixture, DEV and SELECTION splits with checksums
tests/               unit, end-to-end and security tests
docs/adr/            architecture decision records
scripts/demo.sh      the full loop in one command
```

## License

Apache License 2.0. See [LICENSE](LICENSE).
