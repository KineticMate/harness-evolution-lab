# P25 — restricted Codex runner: offline evidence

## Boundary implemented

`hel.adapters.codex_runner` has one canonical plan: a local `codex exec`
command with `--ephemeral`, `--ignore-user-config`, `--sandbox read-only`, a
pinned model/effort, JSONL output, and a prompt on standard input. The planner
rejects altered commands, remote/cloud flags, blank prompts and non-Git paths.

`run_in_isolation` deliberately has no subprocess implementation for Codex.
It accepts an injected local runner only after `approved=True`, copies the
checkout to a temporary directory, omits `.env*`, `.codex`, Git history and
generated bulk, re-plans against that copy, and runs an independently supplied
hidden check afterwards. The source fingerprint is compared before and after.
The callback receives neither the original checkout nor the hidden checker.

This is an isolation/reproducibility primitive, not a claim that a copied tree
is a complete operating-system sandbox. A future live runner requires its own
review of subprocess limits, network policy, filesystem mounts and a fresh
human quota approval.

## Receipt and accounting boundary

The receipt keeps only event kinds, thread identifier, command-item count,
terminal status and a hash of the raw JSONL. It intentionally retains no model
prose, tool output, prompts or credential values. A timeout is recorded as a
timeout even if the stream has no terminal event. Subscription quota and OpenAI
API spending are separate: every P25 receipt has `billing_kind` set to
`subscription_quota` and `api_spend_usd` set to `null`; the module does not
invent a dollar conversion.

## Reproducible offline exercise

Run:

```bash
python scripts/codex_synthetic_exercise.py
pytest -q tests/test_codex_runner.py
```

The script builds a tiny temporary Git checkout, places a dummy `.env` next to
the public fixture, and injects three synthetic JSONL events. The stand-in
asserts that the copied checkout has no `.env`; a separate hidden check asserts
the fixture is unchanged. It starts no `codex` executable, contacts no model
or API, and has zero API spend and zero subscription quota consumption.

The full test suite additionally covers refusal without consent, malformed
JSONL, multiple threads/completions, blocked downgrade attempts and a timeout
receipt. The synthetic exercise validates runner boundaries only; it does not
measure coding-task success or model quality.
