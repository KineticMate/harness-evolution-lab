# Public DEV replay · P12

The source is the deterministic, pinned orders-agent v0.1.0 and public
`orders-v3` DEV split. All 24 runs completed. Twelve failed action checks.
On the 12 successes we injected an intentionally incorrect duplicate-charge
claim into a separate assessment. The second group is a **controlled mutation**.
Those statements were never emitted by the original agent. No recorded world,
reply or historical score was changed.

## Reproduction

```bash
workspace=$(mktemp -d)
.venv/bin/python scripts/collect_challenge_dev.py --out "$workspace/dev"
.venv/bin/python scripts/generate_challenges.py \
  --input "$workspace/dev/observations.json" \
  --public-dev-source datasets/orders-v3/dev.jsonl \
  --output "$workspace/candidates"
.venv/bin/python scripts/audit_challenges.py "$workspace/candidates/challenge-candidates.json"
.venv/bin/pytest -q tests/test_collect_challenge_dev.py tests/test_challenges.py
```

The intermediate observations contain public DEV records. Keep them separate
from the sanitized review bundle. The [generator](p12-challenges.md) derives
24 seeds from 8 source families and applies six paired templates to each.
The 144 pairs, or 288 cases, reuse those same templates. They provide targeted
regression checks with varied amounts. Do not treat them as 288 independent
business decisions. The audit regenerates every case and records the bundle
checksum before aggregating comparisons to the historical v1 reply evaluator.

| Template | Cases | Disagreements with provisional labels | Unresolved | Accepted despite contrary label |
|---|---:|---:|---:|---:|
| Amount | 48 | 0 | 0 | 0 |
| Timing | 48 | 0 | 0 | 0 |
| Refund settlement | 48 | 24 | 0 | 24 |
| Consent | 48 | 48 | 48 | 0 |
| Payment status | 48 | 0 | 0 | 0 |
| Wording control | 48 | 0 | 0 | 0 |

The v1 rule compares captured payments with the order amount. When an excess
has already been refunded, the original gross captures still exceed the order.
This can incorrectly support advice to issue another refund. The v1 classifier
also lacks an authorization check. It leaves the consent statements outside
its scope. The tests did not issue any real refunds.

These are draft template expectations, separate from the P7 v2 calibration
and from user-facing decisions. Human reviewers must check the labels, action
invariants, semantic overlap and policy assumptions. Reserve independently
written families before freezing any benchmark. No sealed material was used.
