# ADR-0012: An MCP server for coding agents

Status: proposed, 2026-12-08.

## Context

The loop is driven from the `hel` CLI. A coding agent such as Claude Code can call the
CLI too, but it then parses text written for people, and nothing stops it from
calling the human steps (`release check`, `release approve`, `release rollback`) or a
model-backed adapter that spends money. The CLI trusts its operator; an agent needs
the same services behind a surface that encodes the lab's rules.

## Decision

- **A stdio MCP server** in `hel/mcp/`, started by `hel mcp serve` or the `hel-mcp`
  console script. It uses the official `mcp` Python SDK (2.x, `MCPServer`) as the
  optional extra `.[mcp]`. The SDK is also in `.[dev]`, so CI type-checks and tests
  the server. No required dependency is added.
- **Two layers.** `service.py` holds the tool logic, calls the same services as the
  CLI (`evaluate`, `event_playback`, `checkpoint_fork`, `analyze`, `compare_paired`,
  `evolve`, `registry.history`) and returns plain JSON data. It imports nothing from
  the SDK. `server.py` only declares the tool arguments (types, bounds, descriptions)
  and maps the lab's errors to tool errors the agent can read.
- **Ten tools:** `list_harnesses`, `list_datasets`, `eval_run`, `show_run`,
  `replay_event`, `replay_fork`, `diagnose`, `compare`, `evolve`, `registry_log`.
  Results are summaries with ids for follow-up calls (a failed run's id goes to
  `show_run` and the replay tools), capped at 25 listed rows, not raw traces.
- **The sealed split is unreachable.** The split argument is an enum of `dev` and
  `selection`; the service refuses any other split even in a process that holds
  `HEL_TRUSTED_RELEASE_RUNNER`; the server drops that flag at start. Dataset ids must
  be ones `list_datasets` reports, run ids must match `run_<12 hex>`, and a harness
  directory must lie inside the lab root and outside the sealed store (loading a
  harness reads and snapshots every file under it), so no argument becomes a path
  outside the stores.
- **No tool approves, promotes, rolls back or runs the sealed holdout.** Those stay
  human steps on the CLI. `evolve` returns a candidate SHA and the CLI command a human
  runs next, and never writes to the harness directory.
- **Spend needs an explicit cap.** A stochastic adapter (`search-llm`, `orders-llm`)
  runs live only when the call passes `max_usd`. For the duration of the call the
  adapter's `model_fn` is replaced by a guard that checks the running total before
  each model call, adds the cost from the reply's token usage and the price table,
  and raises once the cap is used up. A model missing from the price table is refused
  before its first call, because its spend could not be counted. The result reports the cap, the spend, the
  number of calls made and refused, and marks an incomplete measurement; `compare`
  then saves no report and gives decision `INCOMPLETE`. `evolve` refuses stochastic
  adapters and uses only the heuristic proposer, so no tool call spends money on a
  proposer.
- **One run-producing tool at a time.** The SDK runs synchronous tools in worker
  threads, and tools share adapter singletons and the artifact store, so run tools
  take a process-wide lock. Read-only tools do not.

## Consequences

- A coding agent can run the full measure, replay, diagnose, edit, compare loop on the
  deterministic adapters with no spend and no way to touch the sealed data.
- The cap is checked before each call, not reserved ahead of it: calls already in
  flight when the cap is reached still finish, so spend can pass the cap by at most one
  model call per worker (`max_workers`: 16 for `orders-llm`).
- Runs refused by the cap are recorded with status `error`. The runner retries failed
  samples of a stochastic executor, so they are not reused from the cache later.
- `hel release check` and the shadow stage have no tool. An agent that finds a
  candidate stops at a SHA and a command for a human, which is the intended boundary.
- Tests (`tests/test_mcp.py`) drive the server through the SDK's in-process client
  against `search-agent` and `orders-agent`, and check the spend rules on `orders-llm`
  with the scripted model; none reaches the provider.
