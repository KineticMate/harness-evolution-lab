# ADR-0005: Sealed holdout as a trusted subprocess with a query ledger

Status: accepted, 2026-11-15

## Context

The proposer must not learn from the release test, directly or through repeated
feedback. A separate service with its own IAM role is the right end state and too
much infrastructure for a single-machine tool.

## Decision

- The sealed split lives outside the checkout (`HEL_SEALED_DIR`, default
  `~/.hel/sealed`). `load_dataset(..., "sealed")` raises unless called inside the
  release runner process.
- `hel release check` spawns `hel.control.sealed_runner`. It writes traces to a
  private directory next to the sealed data and prints aggregates only: no task IDs,
  no queries, no per-task rows.
- A ledger counts distinct (baseline, candidate) checks per sealed dataset checksum
  and refuses beyond `max_holdout_queries`. Repeating a check is free.

## Consequences

- The structure and tests of isolation are in place, enforced by process and
  directory boundaries. A user on the same machine can still read the files; real
  secrecy needs OS permissions or a remote runner.
- The bundled holdout is generated from a public seed so that the demo and CI are
  reproducible. It demonstrates the mechanism and is not a secret test set.
- Per-category aggregates are returned and leak a little; acceptable at five checks.
