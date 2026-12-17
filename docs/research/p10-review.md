# Prospective study review · P10.3

Use `hel.studies.model_review.StudyPlan` to bind a [matrix](p10-matrix.md),
baseline cell and thresholds before collecting results. Archive the plan and
its `digest()` externally. A new baseline, order or threshold changes the digest.
This is an integrity check, with no identity verification.

Pass one validated `Observation` per cell in the scheduled order to `review`.
Each family contributes the same number of observations. A successful outcome
must be covered and safe. Use measured end-to-end wall seconds and comparable
recurring USD, including all paid components. Supply separate, attributable
optimization costs for all four configurations. The review averages paired
quality differences within families, uses one safety observation per family
and flags any unsafe repeat in that family. The p95 is over individual runs.

The caller supplies separate calibration and A/A noise decisions. Neither can
be inferred from a good point estimate. The decision abstains when calibration
or noise clearance is missing, or when there are fewer than two repeats.
These flags are caller attestations. The synthetic planning cards are identified
in the result. The returned dictionary is an **unsigned offline** report. It
provides no deployment authority. A real decision needs a prospective plan,
independently verified inputs and a separate reviewer.

Run the end-to-end synthetic check with
`.venv/bin/pytest -q tests/test_model_review.py tests/test_model_matrix.py`.
It exercises a complete 2 × 2 × 10-family × 3-repeat matrix, missing and
duplicate observations, plan drift, an eight-request synthetic break-even,
an unsafe pass, absent calibration and absent noise clearance.
The [historical pilot](p10-archive.md) is ineligible for this protocol.

## Historical owner decision

On 2026-12-16 the project owner explicitly accepted **ABSTAIN** for the
312 historical observations. The [separate decision](p10-archive-signoff.json)
is bound to the canonical SHA-256 digest of the reproduced P10 archive report.
It grants neither execution nor deployment authority. The review record documents
a human decision. It does not cryptographically authenticate the reviewer.
`hel.studies.model_signoff.export` refuses a changed report, a different
recommendation or an existing output file. Prospective model selection also
requires non-synthetic evidence and both quality clearances.
