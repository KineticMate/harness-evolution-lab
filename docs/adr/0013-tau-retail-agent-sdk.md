# ADR-0013: tau-bench retail on the Claude Agent SDK

Status: proposed, 2026-12-08.

## Context

The adapters so far are agents written for this lab: a deterministic search agent, a
scripted support agent and a hand-written model loop (`orders-llm`) on a twin designed
here. That shows the loop works on its own examples. It does not show that it works on
an agent built with a real agent framework, or on a benchmark someone else wrote and
others report numbers for.

## Decision

- **Benchmark: tau-bench retail** (Sierra, MIT). Its users, orders, products, tool
  schemas and tasks are vendored under `hel/adapters/tau_retail/data/` with the
  license and the upstream commit (`SOURCE.md`), 276 KB compressed. The 16 tools are
  re-implemented on the lab's `World` with the upstream error strings, so every write
  is a world commit event that replay, fork and the checks see.
- **Framework: the Claude Agent SDK.** The agent is one SDK `query` per task. Built-in
  tools are off, no user or project settings are loaded, the session is not persisted
  and `CLAUDE_*` variables of the parent process are blanked. Its only tools are the 16
  retail tools, served by an in-process SDK MCP server whose handlers call the
  `ToolGateway`. Tool calls are therefore traced, budgeted and recorded like those of
  the other adapters; the model loop belongs to the SDK.
- **Single-turn variant.** tau-bench simulates the customer with a second model. Here
  the agent gets the customer's whole brief (the task's `instruction`, in the second
  person) in one message and must finish without asking anything. This removes the
  user simulator's cost and noise, and changes the task: a policy that tells the agent
  to wait for an explicit "yes" now makes it stop before the write. Numbers are not
  comparable with published tau-bench scores.
- **Expected state from the gold actions.** The dataset builder runs each task's gold
  actions on the same tool implementations and stores the records they change. Checks:
  `record_equals` for each changed order or user record, `only_changed` against other
  writes (`writes_at_most(0)` for tasks with no gold write), and `reply_contains` for
  each of tau-bench's required outputs, matched in the agent's last message. Gold
  actions that fail upstream (tau-bench keeps some) are kept and change nothing, as
  upstream. The world for a task holds only the customer's user record and orders, not
  the whole database, so a write to another customer fails.
- **Splits.** The 115 test tasks are split by customer into SELECTION (62 tasks, 27
  customers) and SEALED (53 tasks, 26 customers). DEV is the first task of 60 customers
  from the 500 train tasks who are not in the test set, skipping tasks whose gold
  writes fail. Train tasks have no required outputs, so DEV has no `reply_contains`
  checks and SELECTION has them on 26 tasks: a known shift between the splits.
- **Harness surface.** `prompts/system.md` (frame), `prompts/policy.md` (tau-bench's
  retail policy), `prompts/tools.yaml` (one description per tool) and
  `policies/model.yaml` (model, turn limit, effort). The baseline is the upstream
  policy unchanged, with model `claude-haiku-5-5` and 30 turns.
- **Cost.** The SDK reports an estimated USD cost per query from token counts and its
  price table. It goes into the run's `cost_units`, the budget in `harness.yaml` and
  the MCP spend cap. When the SDK runs on a Claude subscription login, no money changes
  hands per call and the figure is an estimate of what the API would charge.
- **No event replay.** Event playback would need to replay the SDK's model calls,
  which the lab does not record. `run` refuses replay mode with `ReplayUnsupported`.
  Checkpoint fork works: the world is restored and a new live run continues from it.
- **Tests never start Claude Code.** A scripted agent replays the gold actions through
  the same tool callback; a test fixture makes the real SDK entry point raise.

## Consequences

- The loop now measures an agent built with a public framework on a public benchmark's
  data, tools and tasks.
- Runs are stochastic and cost money or subscription quota; use `hel eval noise`
  before trusting a delta, and pass `max_usd` through MCP.
- `hel replay event` does not work for this adapter; the sealed holdout and the A/B
  comparison need live runs.
- The single-turn variant and the trimmed world make scores incomparable with tau-bench
  leaderboards. They compare harnesses of the same agent with each other, which is what
  the lab does.
