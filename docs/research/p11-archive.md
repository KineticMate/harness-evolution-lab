# P11.3 · Orders routing counterfactual

The [aggregate receipt](p11-model-shadow-v1.json) describes a read-only replay of
the frozen orders-pl-new SELECTION archive. The same 18 families appear once
in each of the base and alternative harness blocks. The traffic mix weights
each block equally. There are 36 decisions per policy and only 18 distinct
families. The study is retrospective and unsuitable for tuning.

The fixed selectors take every archived Haiku or Sonnet result. The shadow
selector uses only the incoming Polish query. A payment or refund substring
from the fixed list in `hel/studies/routing_archive.py` selects Sonnet directly.
Other requests select Haiku. There is no second billed model step. The selector
runs before reading archived outcomes and receives no tool state, category,
gold labels or model durations. This hypothetical policy cannot be installed
by the study. The eligible policy still honors the accepted P10 ABSTAIN.
See the [separate P12 evaluator rehearsal](p11-shadow.md).

| Selector | Action failures | Reply contradiction signals | Calls | Historical usage USD | Model p95 |
|---|---:|---:|---:|---:|---:|
| Haiku | 0 | 2 | 94 | 0.0214517 | 4.380 s |
| Sonnet | 0 | 1 | 94 | 0.3860200 | 6.439 s |
| Shadow | 0 | 1 | 94 | 0.2496651 | 6.439 s |

The shadow chose Sonnet for 22/36 decisions. In 20 of those, Haiku had
no recorded failure or pending reply review. Both Haiku contradiction signals
were escalated. One persisted with Sonnet in the alternative harness. The
base harness had zero shadow contradiction signals. No new failure versus
the matched Sonnet arm triggered a rollback. A separate injected regression
test restores the fixed Sonnet selector in the shadow and checks identical
metrics. The production decision remains **NO_CHANGE**.

A failure signal is the union of a failed action and a contradicted reply under
the archived P7 profile. Unknown replies are reported separately. A reply
outside that profile's scope is not a full business-quality assessment. The
miss rate is missed Haiku failures over all observed Haiku failures. Observed
success under one model does not establish that an escalation was unnecessary
on future traffic. P7 calibration and A/A clearance remain outstanding.

Costs represent a choice among previously billed responses at historical
rates, including all model calls from each selected trace. The three columns
of evidence overlap. Do not add them as new spend. No provider, payment API,
review queue or twin write was invoked. Additional spend was zero. Human
review cost is zero for this replay because it selects only model arms. The
separate manual fallback has no priced queue. Latency uses summed recorded
model wall time per request and excludes local tools, routing and review.

## Reproduce

The P10 auditor verifies receipts and their token accounting first. A changed
P10 report, unknown traffic plan or unpaired block stops the replay. Use a
new output file.

```bash
out=$(mktemp -d)
.venv/bin/python scripts/replay_routing_archive.py \
  --root artifacts/pilots/claude-10-20261216 --out "$out/report.json"
cmp "$out/report.json" docs/research/p11-model-shadow-v1.json
.venv/bin/pytest -q tests/test_routing_archive.py
```
