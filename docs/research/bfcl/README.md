# Does a frozen tool-calling policy transfer?

F21 improved the measured score on both models in both samples. On the second
sample, the clearest evidence is for Sol over baseline. The experiment leaves
open how much automated search adds over a carefully written instruction.

## Audit the scores

Run `python3 docs/research/bfcl/check.py` from the repository root or
`python3 check.py` next to [grades.csv](grades.csv). Python 3.11+ is enough.
The [checker](check.py) validates the paired design, counts errors, checks
the shared validation passes and recomputes the six adjusted comparisons.
It reads 6,000 graded rows, including shared passes. Every row specifies a
public task ID, model, repeat, treatment, correctness, retry and empty output.

The export supports an arithmetic audit. It excludes provider IDs, model
outputs and private ledgers. Regrading the original calls, checking token
usage and authenticating the API responses require additional records.
Full replay also requires the original source revision because the study
manifests pin source hashes. This distribution separates BFCL helpers from
the original experiment code. The included grades need no external files.

### Optional reference checks

To check the sampling and reference answers locally, download the pinned
BFCL wheel as data. The loader verifies its SHA-256 before importing the
checker. These tests make no model calls.

```bash
python -m pip download --only-binary=:all: --no-deps bfcl-eval==2026.3.23 -d artifacts/validation/bfcl/vendor
python -m pytest -q tests/test_bfcl*.py
```

## Protocol

- [BFCL v4](https://gorilla.cs.berkeley.edu/leaderboard.html), [bfcl-eval 2026.3.23](https://pypi.org/project/bfcl-eval/2026.3.23/).
  Each set contains 25 simple Python, 25 multiple-choice tool selection,
  25 parallel and 25 irrelevant-tool tasks. We filtered for single-turn
  ASCII requests and supported tool schemas up to 4,000 serialized characters.
  Sample A favors short tool lists. Sampling differs in B. Neither set is a
  random draw from the full leaderboard. Public data may be in model training.
- [Selection](../../../scripts/bfcl_fresh.py) and [follow-up](../../../scripts/bfcl_ablation_cases.py)
  exclude prior task IDs and exact questions. Normalized tool names do not
  cross samples. Two names each appear twice within B. Related tasks may
  still be correlated. B was designed after observing A, with F21 unchanged.
- [Runner](../../../scripts/bfcl_four.py) uses native Responses function calling,
  low reasoning effort and a 768-token output limit. The [grader](../../../scripts/bfcl_cases.py)
  restores dotted function names and uses the BFCL Python AST checker.
  For irrelevant tools we require a completed nonempty answer without calls.
  No external tool runs. Reply quality and real side effects remain untested.
- Sol proposed two rewrites per method per generation for three generations.
  Terra scored them on 100 development tasks. Within each family, ties favor
  fewer irrelevant calls and then lower inference cost. The baseline was
  kept separately. Random Search sampled rewrites without score feedback.
  F21 is generation 2, candidate 1 of the full family. Its routing and
  validation logic was written in advance. The model proposed the instruction.

## A · First held-out sample

Correct responses out of 200 per cell, two runs on the same 100 questions.

| Model | Baseline B | Random R32 | Prompt P32 | Full F21 |
|---|---:|---:|---:|---:|
| GPT-6.1 Terra | 172 | 179 | 174 | 186 |
| GPT-6.2 Sol | 157 | 166 | 173 | 181 |

## B · Component study

[Component definitions](../../../scripts/bfcl_ablation.py) use the same
[F21 planning and validation code](../../../scripts/bfcl_full.py).
P is the instruction inside F21, distinct from P32 in A. S adds fixed
schema and applicability guidance. R adds planning text selected from
the request and available schemas. V validates B. Full validates PSR.
These two pairs share their initial calls. No HEL retry was triggered.

| Configuration | Terra / 200 | Sol / 200 |
|---|---:|---:|
| B · Baseline | 177 | 143 |
| P · Evolved instruction | 182 | 165 |
| R · Routing | 182 | 152 |
| S · Fixed guidance | 182 | 173 |
| V · Validation | 177 | 143 |
| PR | 179 | 172 |
| PS | 181 | 179 |
| SR | 183 | 171 |
| PSR | 186 | 180 |
| Full · F21 | 186 | 180 |
| M · Independently scripted by another AI agent | 137 | 125 |

[M](../../../scripts/bfcl_manual.py) requested only tool calls. On irrelevant
tasks that sometimes produced empty output. Counting empty responses as
abstentions after the fact raises M to 179 and 172. M is a weak control for
expert engineering. We did not test a human-authored competitor.

We sum paired score differences within each question before flipping signs
in an exact two-sided permutation test. Holm adjustment covers Full versus
B, P and M on each model. Adjusted p for Full versus B was 0.3594 on Terra
and 0.000105 on Sol. Against P it was 0.4375 and 0.0657 respectively.
This design does not establish that evolution beats expert prompting.

## Frozen F21 instruction

> Use available functions to fulfill the user’s request. Make all necessary calls and no irrelevant ones. Run independent calls in parallel; batch operations into one call only when its schema explicitly supports batching and preserves each requested operation. Run dependent calls in sequence. Supply every required argument and only relevant optional arguments supported by the request or context. Follow declared types and constraints exactly; omit unspecified optional arguments rather than guessing or passing null. If no function applies, make no call.
