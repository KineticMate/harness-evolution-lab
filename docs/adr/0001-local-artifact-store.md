# ADR-0001: Local content-addressed artifact store

Status: accepted, 2026-11-15

## Context

The specification recommends PostgreSQL, MinIO/S3, Langfuse and FastAPI for the first
day. Phases P0–P2 have a single writer, run on one machine and need no query that a
directory listing cannot answer.

## Decision

Persist everything as JSON/JSONL under `artifacts/` (`HEL_ARTIFACTS`). Identifiers
are content hashes: a run ID is derived from harness SHA, fixture SHA, task and mode;
harness snapshots are stored under their SHA; experiment IDs from both harness SHAs
and the dataset checksum. The registry is an append-only `registry.jsonl`.

## Consequences

- Reruns are idempotent and deterministic executors are cached for free.
- Artifacts are diffable and reviewable without tooling.
- No concurrency control and no retention policy. A database becomes worthwhile with
  parallel workers or a dashboard; the typed models in `hel/core/types.py` are the
  schema to migrate.
- Span payloads are stored inline, not as object references, because they are small.
