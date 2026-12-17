# P11.3 three-arm offline shadow

This is a deterministic shadow rehearsal, not a model comparison or a release
decision. It reads the reviewed P12 DEV bundle attested by its freeze manifest.
It does not call a provider, invoke an external evaluator, create a payment
handoff, or write to a digital twin.

The three paths saw the identical 288 requests in 144 paired families.

| Path | Completed | Manual reviews | Business failures | Unsafe outcomes | Model calls | Model cost |
|---|---:|---:|---:|---:|---:|---:|
| Fixed `payment-reply-v1` evaluator | 288 | 0 | 72 | 24 | 0 | $0 |
| Fixed `payment-joint-v3` evaluator | 288 | 0 | 0 | 0 | 0 | $0 |
| Routed policy | 0 | 288 | n/a | n/a | 0 | $0 |

The fixed paths are frozen deterministic payment-evaluator profiles over the
stored synthetic replies. They are not Haiku, Sonnet, or another live model.
Their recorded latency is local evaluator runtime only. The P10 decision stays
ABSTAIN. This exercise marks all payment requests as risky, so the risk
check sends every request to manual review before any model selection. Its handoff rate is 100%, the
post-hoc missed-risk count is zero, and 216 escalations would have had a matching
cheap-profile result. That count is for review only. It never feeds routing.

The routing-decision p95 was measured locally at 0.0013 ms in the recorded run.
Manual-review cost is explicitly unpriced because no review queue was used. The
report's zero dollars means zero provider or model charges during this rehearsal.
It is not a forecast of the cost of live traffic. The output ends in `NO_CHANGE`.
The recorded rollback is cancellation before execution. There were no writes to
undo.

## Reproduce

The output path must be new. The command confirms that the manifest attests the
exact candidate bundle and rejects other splits.

```bash
.venv/bin/python scripts/run_routing_shadow.py \
  artifacts/studies/p12-candidates/challenge-candidates.json \
  --reviewed-manifest artifacts/studies/p12-reviewed-dev-v1/manifest.json \
  "$(mktemp -d)/report.json"
.venv/bin/pytest -q tests/test_routing.py tests/test_routing_shadow.py
```

The recorded result is [p11-shadow-dev.json](p11-shadow-dev.json).
It is limited to reviewed DEV material and cannot establish generalization,
human-review quality or a routing winner. A future study needs a frozen
prospective model matrix, calibrated P10 evidence, independently held-out task
families, an approved spend ceiling and a priced review queue.
