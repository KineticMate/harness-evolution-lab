# ADR-0007: Stateful digital twin and state-based evaluation

Status: accepted, 2026-11-16

## Context

Until now every task was scored from what the agent returned: a ranked list of ids.
Nothing evaluated what an agent changes, no agent had a write tool, and
`checkpoint_fork` replay had nothing to fork. Specification section 8 and roadmap
phase P3 ask for a simulated world that several tools read and write, scenarios with
an initial state and assertions on the final state, flow coverage, and a fork from a
recorded checkpoint.

## Decision

- **One `World` per run.** `hel/twin/world.py` holds tables (table -> id -> record)
  with `snapshot`, `restore`, `commit` and `events`, as in specification 8.2. The
  runner builds a fresh `World` from the task's `WorldSpec` for every run, so nothing
  a run writes reaches another run, and the same seed always starts from the same
  state. Tools change the world only through `commit`, which records one event per
  write.
- **The world is gold-side data.** `Task.world` (initial state and perturbations) and
  `Task.checks` live on the evaluation side, like gold labels. The agent receives
  `TaskInput` only and sees the world through tools.
- **Writes are allowed only into the simulated world.** The gateway still denies a
  write tool by default. The runner allows writes only when it has built a per-run
  `World`, which is the only thing the tools can reach. `event_playback` builds no
  world and no tools: every output, writes included, comes from the cassette.
- **Assertions from a registry, never `eval`.** A check is `{check: name, args}`.
  `Check` refuses names that are not in `hel/twin/checks.py`. Each check also says
  what it detects (a missing outcome, a change outside scope, a write where none was
  allowed), which drives the failure taxonomy.
- **Scoring profile `world_state_v1`.** A task with checks is scored from the final
  state: success means every check passes. What the agent says it did is ignored.
  `recall` reports the share of checks passed; `mrr` is 0. The `Score` shape stays
  the same, so comparison, statistics and gates work unchanged.
- **Checkpoints after every tool call.** `world.json` in the run directory holds the
  initial state, the state and event count after each call, the final state and the
  events. `checkpoint_fork(run, harness, at=N)` serves the first N calls from the
  cassette (gateway mode `fork`), restores the world as it was after call N, and runs
  the rest live on that copy. A harness that makes a different call before N fails
  with a cassette miss instead of silently mixing two trajectories. The source run is
  never modified.
- **Flow graph per adapter.** An adapter may declare `flow_graph()`. A run's path is
  `entry -> intent -> tool calls -> end`. `hel eval coverage` reports visited and
  untested edges and transitions the graph does not allow.
- **A scripted agent first.** `hel/adapters/orders` is a deterministic support agent
  over an orders and payments service (`get_order`, `list_payments`,
  `refund_payment`, `cancel_order`, `create_ticket`). Its harness is two YAML files:
  intent phrases and action rules. Version 0.1.0 is deliberately naive, so evolution
  has real failures to fix.
- **The twin charges nothing.** The simulated service reports zero cost and latency.
  Its price and speed are not part of the harness under test, and charging for calls
  would make the gate penalise a correct fix that needs one more call. A model-backed
  agent on the twin is charged its own tokens.

## Consequences

- The first `orders-v1` draft had 2 families per category and split. Every correct,
  regression-free fix was rejected with a 95% CI of [+0.0, ...]: when a fix helps one
  category, a family resample often contains none of its 2 families. The dataset now
  has 5 families per category and split (105 tasks per split). The gate was not
  changed. A fix that repairs only part of a category can still fall short, and
  `NO_CHANGE` is then the correct result.
- Coverage found a dataset gap on its first run: DEV had no fault on `get_order`, so
  no change to retry handling could be observed there. Faults are now spread so every
  split has every faulty tool.
- Single-sentence families vary only in greeting and sign-off. They carry one wording
  each and are as independent as the three-paraphrase families.
- Not built yet: a model-backed agent on the twin, generated (not hand-listed)
  scenario phrasings, and perturbations other than errors and latency (stale reads,
  concurrent writes, prompt injection in records).
