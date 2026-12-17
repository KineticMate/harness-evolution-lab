# Dashboard privacy boundary

`hel dashboard build` is a read-only presentation of the local artifact store. Its
privacy boundary is stricter than the store's own retention policy.

## Inputs the dashboard accepts

- Paths are resolved before reading. A file or nested symlink that resolves under
  `HEL_SEALED_DIR` is skipped.
- Release records are reduced to allowlisted sealed-holdout aggregates. The dashboard
  never reads task rows from the sealed split.
- A run page needs a readable capsule whose `(fixture_id, task_id, query)` exactly
  matches a public DEV or SELECTION task. Runs without this proof are omitted, even
  with `--all-runs`.

## What trace pages show

Trace pages preserve operation names, tool names, span order, statuses, durations,
costs, output counts, write counts and changed field names. They do not render prompt
text, model replies, tool payload values, returned values, errors, world record ids,
world record values or complete world snapshots. The same redaction applies to run
diffs.

This does not delete or rewrite local artifacts. Anyone who can read the artifact
directory directly can still inspect its original JSON and JSONL files. Build the
dashboard from an artifact store with suitable filesystem permissions and share only
the generated static site.

## Audit behavior

Unreadable artifacts can appear as paths in the local problem list. Runs without
verified provenance are omitted. Their contents are never copied into
HTML. The test suite covers nested symlinks into sealed storage and traces whose
capsules cannot prove public provenance.
