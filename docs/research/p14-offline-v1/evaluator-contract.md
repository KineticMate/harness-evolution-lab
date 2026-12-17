# P14 offline evaluator contract v1

This contract describes a dry-run interface only. It does not execute HEL or
Gear. It uses public `search-v1` DEV tasks and the existing deterministic
search harness fixture. An engine receives only the DEV query and task ID. It
returns the task ID, a declared harness digest, `ok` or `failed`, and zero to
five unique catalog IDs in ranking order. The engine receives no gold labels,
catalog scoring rule, score or outcome. The evaluator alone validates catalog
IDs and computes the resulting score after the entire block is returned.

Each block must cover all 117 task IDs exactly once. `failed` has no ranking.
There are no tools, secrets, writes to task systems, model calls, selection
tasks or sealed tasks.

A future common runner must replace this document with an independently reviewed
external evaluator revision that implements the same task and outcome schema.
It must use the identical revision for both engines.
