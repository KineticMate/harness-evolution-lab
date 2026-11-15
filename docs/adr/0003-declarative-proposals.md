# ADR-0003: Proposals are declarative file contents, not code or diffs

Status: accepted, 2026-11-15

## Context

The specification asks for Git worktrees per candidate, a patch parser and a Docker
sandbox. Those exist to contain a proposer that can run code or write anywhere.

## Decision

A `Proposal` is a mapping from relative path to full new file content, plus a
hypothesis, a prediction and evidence trace IDs. The proposer is a pure function of
an Evidence Pack and the current mutable files; it gets no filesystem handle. The
patcher accepts a path only if it is an exact entry of the manifest's
`allowed_mutations`, builds the candidate in its own directory from the base
snapshot, re-checks that nothing else differs, validates every policy against a
strict schema (`extra="forbid"`) and derives the unified diff for audit.

## Consequences

- No patch-parsing attack surface and no sandbox needed while the editable surface
  is YAML interpreted by trusted code.
- Limits (`max_changed_files`, `max_patch_lines`) and the manifest are outside the
  proposer's reach by construction.
- This stops being enough the moment a harness can contain executable artifacts
  (tool implementations, hooks). Those need real isolation first.
- Candidates are directories, not Git commits. `hel release approve` applies the
  reviewed candidate to the working tree and a human commits it.
