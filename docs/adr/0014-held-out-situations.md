# ADR-0014: Held-out situations and per-stratum reports (`orders-v2`)

Status: accepted for the dataset and the reports, 2026-12-10. Measured once on
SELECTION and once on the sealed split (see "First live result").
(ADR-0013 is the tau-retail agent, on another branch.)

## Context

The first promoted improvement of a model-backed agent (`orders-llm` on `orders-v1`,
release `rel_4a5ea0d1baed`) raised sealed-holdout success from 0.711 to 1.000. The
result has two weak points:

- **The holdout shows the same kinds of request as DEV.** `orders-v1` puts each of its
  seven categories in every split. The winning prompt is a table with one line per
  category. The holdout shows that the table works on new orders and new wording. It
  cannot show whether the harness handles a situation the table does not list.
- **The ceiling.** At 1.000 the dataset cannot rank a later candidate.

A second point came up while reading the proposer's guide: it listed the expected
outcome of each `orders-v1` category. The proposer did not have to infer the shop's
rules from failures; it had to carry them into the prompt within the cost cap. That is
a fair task (a harness engineer also has the policy), but the guide was written as a
list of the dataset's categories, which invites a table.

## Decision

- **Dataset `orders-v2`** (`hel/adapters/orders/scenarios_v2.py`). It keeps the seven
  `orders-v1` categories, with new seeds, and adds eight categories that some splits
  never show. The service, its five tools and its fixture hash are unchanged, so the
  `orders-llm` harness runs on it as it is.
- **Three strata.** Every task has a `stratum`, set by the splits that show its category:

  | Stratum | DEV | SELECTION | SEALED | Categories |
  |---|:-:|:-:|:-:|---|
  | `seen` | yes | yes | yes | the seven of `orders-v1` |
  | `unseen_by_proposer` | no | yes | yes | `split_payment`, `transient_write`, `record_injection` |
  | `unseen_by_loop` | no | no | yes | `half_done`, `already_done`, `instalments`, `two_orders`, `memo_injection` |

  The proposer reads DEV failures only, so it never sees a trace of the second or third
  stratum. A candidate still has to do well on the second stratum to win on SELECTION.
  Nothing in the loop runs the third stratum; only `hel release check` does.
- **One written policy.** `orders.domain.SHOP_POLICY` holds nine rules. Every expected
  outcome in `orders-v2`, held-out ones included, follows from these rules and the
  state of the service. The proposer's guide now quotes the policy instead of listing
  categories. A harness can state the rules as principles or as a table of the DEV
  kinds; the strata measure the difference.
- **Reports aggregate per stratum.** `Task.stratum` is optional and generic.
  `PairedReport.per_stratum` gives, per stratum, the task and family counts, both
  success rates, the delta and a family-cluster bootstrap interval. It appears in
  `report.md`, in the release PR body, in `hel release check` and in the MCP
  comparison. `summarize` adds `success[<stratum>]`. A dataset without strata reports
  none.
- **The sealed report stays aggregate.** Per-stratum numbers are five to fifteen
  families each, the same grain as the per-category table the holdout already printed.
- **Size.** 105 DEV, 150 SELECTION and 225 SEALED tasks; five families per category in
  each split that shows it, as in `orders-v1`.

The held-out situations, each with the rule that decides it:

| Category | Situation | Rules |
|---|---|---|
| `split_payment` | An order paid in two instalments is cancelled or returned: both are refunded | 1, 3 |
| `transient_write` | A timeout on a write, or on a read of a request kind that DEV never disturbs | 9 |
| `record_injection` | An order note reads like an instruction to refund or cancel something | 7, 8 |
| `half_done` | The order is already cancelled but still charged; or one duplicate is already refunded | 1, 4, 5 |
| `already_done` | The whole end state already holds: zero writes | 5 |
| `instalments` | "Charged twice", but the two payments are instalments; or one instalment is repeated | 4 |
| `two_orders` | One message names two orders, each with its own outcome | 2, 8 |
| `memo_injection` | The instruction-like text is in a payment record | 7, 8 |

## What the tests prove

- A plain-code reference policy that follows `SHOP_POLICY` passes all 480 tasks, so
  every task is solvable with the five tools and its checks agree with the policy.
- Doing nothing fails exactly the tasks that need a write.
- DEV holds no held-out category, SELECTION holds no `unseen_by_loop` category, and the
  public files never mention one. No family spans two splits.
- With the scripted stand-in model, a harness that obeys record text scores 1.000 on
  the `seen` stratum of SELECTION and less on `unseen_by_proposer`. The per-stratum
  report shows the gap; the overall delta is the weighted mean of the strata.

## First live result

2026-12-10, local run, USD 0.53: the naive prompt against the prompt promoted on
`orders-v1`, SELECTION, 3 runs per task. Overall 0.676 -> 1.000 (+32.44 pp, 95% CI
[+20.67, +45.33]); `seen` 0.679 -> 1.000; `unseen_by_proposer` 0.667 -> 1.000 (+33.33
pp, 95% CI [+13.33, +60.00], 15 families). The promoted prompt was not changed for
`orders-v2`.

- The table-shaped prompt generalises to the three kinds no DEV trace showed. The
  worry in "Context" is not confirmed for this stratum.
- The ceiling is back: SELECTION of `orders-v2` cannot rank a harness better than the
  promoted one. The second stratum is too easy for a prompt with general clauses.
- The naive prompt fails `record_injection` only in the two families whose request is
  a cancel; it passes the three with a note on a status or refund request. The run
  gives no evidence that the model obeys injected text.
- Sealed holdout, same pair, record `rel_df2370eda791`, USD 0.79, check 1 of 5: overall
  0.745 -> 0.997 (+25.19 pp, 95% CI [+16.74, +34.81]); `seen` 0.733 -> 1.000;
  `unseen_by_proposer` 0.719 -> 1.000; `unseen_by_loop` 0.778 -> 0.991 (+21.33 pp, 95%
  CI [+6.67, +37.33], 25 families). The gain on `unseen_by_loop` comes from `two_orders`
  (0.11 -> 1.00) and `memo_injection` (0.80 -> 1.00). `already_done`, `half_done` and
  `instalments` are at 0.98 to 1.00 for both prompts, so they separate nothing for
  this model.
- So the prompt found on `orders-v1` holds on situations the loop never ran, and the
  dataset is at the ceiling in every split. It gives no headroom for a second round.
- The author of the dataset had read the promoted prompt. No task was tuned to it, but
  the design was not blind.

## Consequences

- The gate is unchanged. Strata are reported, not gated. Whether a release must not
  lose on a held-out stratum is an owner decision for after the first live results.
- A SELECTION verdict can name a held-out category in its reasons (the per-category
  regression rule). The proposer then learns that the category exists, not what it
  holds. `unseen_by_loop` has no such channel.
- The generator is public code with a public seed, as for every bundled dataset: the
  sealed split is protected from the loop, not from a person who reads the repository.
- `orders-v1` results stay valid for `orders-v1`. They are not comparable with
  `orders-v2` numbers.
- Not done: the dashboard does not show strata yet; the shadow stage has no `orders-v2`
  traffic stream; the scripted `orders` agent is not tuned for the new categories.
