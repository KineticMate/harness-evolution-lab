# P12: DEV-derived challenge candidates

## Implemented slice

The P12 implementation mines only reviewed, public DEV observations into
sanitized reproducible seeds. A seed preserves the DEV split, category, failure
kind, expected invariant, deterministic numeric seed and a template digest. It
does not retain the source query, task ID, customer/order identifiers, run text,
SELECTION data or SEALED data.

An action-pass/reply-fail observation is deliberately a failure: a correct state
change cannot make a contradicted or review-required customer explanation safe.
The generator produces synthetic candidate families for amount, payment timing,
partial versus fully settled excess, consent, conflicting payment status, and a
wording-only control. A contrast changes only its declared fact; a control keeps
facts and gold fixed while wording changes. Generated facts depend directly on
the seed, and overlap checks reject duplicate normalized facts plus causal field,
duplicate IDs, reserved family IDs and conservative prompt overlap.

Labels are declared by the challenge template, not computed by the scorer under
test. For example, a reply that says another refund is required is contradicted
when the entire excess is already refunded. A consent challenge states whether
authorization has been confirmed; it never infers that a write is allowed merely
because a payment was captured.

## Offline generation

The input must contain `task`, boolean `action_passed`, boolean
`source_is_public`, and one of `supported`, `contradicted`, `review` or
`not_applicable` as `reply_status`. The task must exactly match a record in the
canonical repository DEV JSONL source. This command makes a new blocked bundle:

```bash
.venv/bin/python scripts/generate_challenges.py \
  --input artifacts/studies/p12-dev/observations.json \
  --public-dev-source datasets/orders-v3/dev.jsonl \
  --output artifacts/studies/p12-candidates
```

The destination must not already exist. The output says it requires independent
human review and is never placed in a dataset split, historical report, release
input or deployment path.

## Verification and limitations

Run:

```bash
.venv/bin/pytest -q tests/test_challenges.py
.venv/bin/ruff check hel/studies/challenges.py scripts/generate_challenges.py tests/test_challenges.py
.venv/bin/mypy hel/studies/challenges.py scripts/generate_challenges.py
```

The current payment-reply scorer does not model refund settlement or consent.
The generated full-refund and consent counterexamples therefore intentionally
disagree with that scorer. This is a scored finding for review, not a basis to
change gold labels, promote the bundle, weaken a gate, or deploy a policy.
Semantic-overlap review and independently authored fresh families remain P12.3
human-review work; no benchmark version has been frozen.
