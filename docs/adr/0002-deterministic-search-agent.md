# ADR-0002: A deterministic, policy-driven search agent as the first executor

Status: accepted, 2026-11-15

## Context

The loop has to be trusted before it is pointed at a stochastic agent. An LLM in the
executor adds cost, an API key and run-to-run variance that would hide bugs in the
evaluation machinery itself.

## Decision

`search-agent` is a field-weighted BM25 pipeline whose behaviour is set entirely by
five YAML policies (rewrite, routing, constraints, retrieval, fallback). Its tool,
`catalog_search`, reads a frozen catalog and reports *simulated* latency and cost
computed from its arguments.

## Consequences

- Paired comparisons are exact, free and identical on every machine, so CI can run
  the whole loop.
- One run per task is sufficient; reports state this and that the interval reflects
  task sampling only.
- Results say nothing about LLM agents. Adding one means a new adapter with
  `deterministic = False`, repeats per task and variance-aware statistics; the
  `AgentAdapter` protocol and the gateway do not change.
- Cost and latency gates are exercised but on simulated numbers.
