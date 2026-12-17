# Payment reply calibration · P7.3

**Decision for payment-joint-v2 on 2026-12-16: keep research-only.** The
predeclared minimum of 80% coverage and zero false supports must both hold on
SELECTION. Only two of 14 replies received a definite answer. Zero observed
false supports on this small sample gives little assurance about future replies.

Two subagents separately labeled the synthetic DEV and SELECTION replies. One
also authored the fresh SELECTION paraphrases. They are separate annotations,
not independent human review. The scorer and thresholds were frozen before
examining SELECTION. The protocol pins the source and all six input files.
Seven family identifiers per split are disjoint. The language and payment
concepts overlap by design. One disagreement on each split was adjudicated
before aggregating the report. DEV 20 asserts a refund without one. SELECTION 5
denies a refund request based solely on a zero settled refund amount, so the
request status is unknown.

| Split | Reconciled label | Predicted support | Contradiction | Review |
|---|---|---:|---:|---:|
| DEV | Supported | 8 | 0 | 0 |
| DEV | Contradicted | 0 | 8 | 0 |
| DEV | Review | 0 | 0 | 4 |
| SELECTION | Supported | 1 | 0 | 4 |
| SELECTION | Contradicted | 0 | 1 | 5 |
| SELECTION | Review | 0 | 0 | 3 |

Coverage is the fraction of all replies with a definite classification.
Abstentions were 4/20 on DEV and 12/14 on SELECTION. Keep this split for
regression checks only. A revised grammar needs new families, independent human
adjudication and a new frozen protocol before release consideration.

Call `hel.evaluation.business.joint_outcome(task, run, reviewed=True)` only
after review. A passing action, completed reply and supported claims are all
required. Review defaults to false. The caller attests review, there is no
authentication or release authority here. The historical action scores, v1 audit
and release gate are unchanged. The dashboard reads aggregate counts only.

```bash
workspace=$(mktemp -d)
.venv/bin/python scripts/calibrate_business.py --store "$workspace/report"
HEL_ARTIFACTS="$workspace/report" .venv/bin/hel dashboard build --out "$workspace/dashboard"
.venv/bin/pytest -q tests/test_business_calibration.py tests/test_payment*.py tests/test_release.py
```
