# Roadmap

The next question is whether HEL can repair a failure in an existing agent more effectively than a competent manual change at comparable cost. The current evidence leaves that question open.

## What the experiments changed

| Observation | Engineering decision |
|:--|:--|
| In a [30-task Orders pilot](README.md#shop-policy), giving the model the written policy reached 96.7%. | Give every competitor the same policy and tool documentation before measuring optimization. |
| [Fixed rules beat the evolved instruction alone](README.md#tool-calling) on Sol, 173 to 165 correct proposals out of 200. | Compare with a strong manual edit and isolate each component of the change. |
| [GEAR GEPA](README.md#where-hel-loses) reached the same 88% on an offline search fixture with 43% fewer DEV executions. | Charge for discovery, screening and retries. Compare methods at matched budgets. |
| [WANDS](README.md#when-should-a-search-agent-split-a-request) exposed previously covered items lost by higher-scoring candidates. | Keep per-request regressions visible alongside average success. |
| [Helpdesk](README.md#offline-helpdesk-demo) removed seven unsafe attempts but completed no additional tickets. | Report verified completion, abstention and unsafe actions separately. |

## Next experiment

### 1. Connect one existing agent

Start with one externally maintained agent in a resettable environment. Keep its current model, instructions and tools as the baseline. Use the [adapter contract](docs/adapter-contract.md) to record calls and obtain independent state checks. Reserve fresh task families before examining failures.

**Exit criterion.** A reviewer can reproduce a failure from the trace, verify the expected state independently and identify exactly which files HEL may edit. Stop if task success depends solely on the agent's own reply or the baseline cannot be reproduced.

### 2. Compare three frozen variants

Run the unchanged agent, a human-authored repair and a HEL-selected repair. Give both repair methods identical DEV evidence, policy access and editable surfaces. Record human time separately. Cap model and tool spend, including proposals, validation, retries and failed runs. Run the unchanged agent twice first to measure ordinary variation.

**Exit criterion.** Freeze all variants, evaluation code, sample size, primary measure, safety vetoes and stopping rules before opening fresh families. If the budget cannot distinguish a useful gain from baseline variation, report the pilot as inconclusive.

### 3. Decide on unseen work

Compare verified completion on the same fresh tasks with repeat runs nested within families. Publish paired wins, losses, uncertainty, costs and every new unsafe action. The primary comparison is HEL versus the manual repair.

**Exit criterion.** Claim an advantage only if the paired lower confidence bound exceeds the predeclared useful gain, the cost cap holds and no new unsafe action appears. Otherwise retain the baseline and publish the failure analysis. Further tuning requires a new evaluation set.

## Before production writes

The [runtime](docs/architecture.md#runtime-verification) currently demonstrates local fault handling. A production integration also needs durable write identities, a reconciliation source outside the agent and an operator-controlled rollout.

Test a crash after a write but before the acknowledgement. Restart the worker and deliver the same request concurrently. Require exactly one verified effect, an audit trail across both attempts and a tested rollback path for the harness. If the result is ambiguous, block automatic retry and route the case to an operator. Rolling back a harness cannot undo a real refund.

## Earlier plans

The [evaluation](docs/EVOLUTION_ROADMAP.md), [experiments](docs/DEVELOPMENT_P7_P14.md) and [runtime](docs/DEVELOPMENT_P15_P23.md) plans record previous development cycles. The [research index](docs/research/README.md) links to the evidence behind them.
