# P14.2 offline execution addendum

This addendum covers only the paired public DEV compatibility check in the
[preregistration](../p14-preregistration.md). The archived P14.1 admission
remains unchanged. The owner requested this offline run on 2026-12-16. A
separate reviewed runner digest binds the P14.2 CLI to the frozen request,
the staged code and dependencies, the external evaluator implementation,
the GEAR Python tree, both harnesses and the stop rules. There is no live mode.

## What each engine controls

* HEL uses its incumbent selector and proposal ranker with a single proposal.
* GEAR uses the pinned Python RandomSearch workflow. Its steps request the
  anchor, generate a candidate and evaluate the pair. A repeated anchor
  request reuses existing neutral evidence inside the attempt. It causes
  no additional evaluation. The adapter supplies a fixed neutral 0.5
  signal to advance the state machine. No measured quality reaches it.
* Both receive the same candidate from the deterministic HEL search proposer.
  A fixed synthetic constraint trigger with zero observations selects the
  preregistered operator. The staged policy must differ only in the semantics
  of negation handling. No measured outcomes guide generation or ranking.
* Both invoke the same search executor over identical redacted inputs.
  Each controller gets task IDs and a continuation signal after paired validation.
  Queries and rankings stay outside the controllers.
  The parent alone checks and scores the returned catalog IDs using
  [DevEvaluator](../../../hel/studies/gear_evaluator.py). Its implementation
  digest in the runner manifest supplements the original interface document.

The comparison exercises real upstream search control flow with a restricted
action space. It cannot measure independent proposal quality, learned search,
native GEAR deployment, provider cost efficiency or production behavior.

## Exposure and accounting

Each seed starts four fresh Python processes, a separate controller and
executor per engine, with disjoint fixture directories and independent
receipt stores. Each process runs with isolated interpreter
flags, an environment containing only HOME and PATH, and a macOS sandbox
installed before loading staged dependencies or receiving any task inputs.
The sandbox allows read access to its fixture, common code, interpreter and
required system libraries. A sibling read, a file write and a loopback bind
must all fail. Each controller also checks that it cannot read the catalog or
the index implementation. Workers have no evaluator, dataset files containing labels,
external tools, writable workspace or provider credentials. The read-only
in-memory catalog lookup is part of the shared executor.

The parent waits for a complete matched block before releasing the next one.
Only the fixed baseline and candidate are allowed. There are no retries,
response caches or cross-seed state. The catalog index is cached within each
block and cleared between blocks. Identical read-only catalog call counts and
synthetic cost units are required within each pair. The starting order is
reversed for seed 29. Workers run concurrently, so adding their times does
not measure elapsed study time. Controller timing includes lazy imports and
excludes execution and time spent in the callback. Provisioning includes
per-arm staging and interpreter startup. The elapsed time includes shared
preparation, scoring and bootstrap computation. No human labor is priced.

Existing forbidden items in the starting retrieval rankings are scored as
quality failures. The runner stops on any newly returned forbidden ID per
task, a protected pass becoming a failure, an execution error, missing or
unmatched receipts, unequal ranking hashes, budget mismatch or timeout.
Absolute forbidden hits are reported separately for both stages. A stopped
study retains partial evidence and has no imputed scores.

## Reproduction on macOS

Use the reviewed local checkout and a local GEAR checkout at the pinned
commit. The CLI verifies the Git tree and each staged Python blob. It makes
no download. Set P14_GEAR_ROOT to the local GEAR repository root. Run from
the HEL repository root with its development virtual environment.

```bash
.venv/bin/python -Bm scripts.run_gear_offline --gear "$P14_GEAR_ROOT" --preflight
.venv/bin/pytest -q tests/test_p14*.py tests/test_gear*.py
```

Preflight uses two invented inputs. If the digest differs from the review,
inspect the drift and review that build before executing it. For a separately
accounted reproduction with the reviewed digest and a fresh output directory,
use the following command. Never pool a reproduction with the original study.

```bash
.venv/bin/python -Bm scripts.run_gear_offline --gear "$P14_GEAR_ROOT" \
  --reviewed-offline-sha "$REVIEWED_SHA" --out "$NEW_OUTPUT"
```

## Pre-execution review

An independent agent rejected the first design because the controller and
executor shared a process. After the split, the reviewer reproduced the
synthetic preflight, checked the controller access denials, the real upstream
workflow and the paired stop conditions, and gave GO for public offline DEV
only. The reviewed runner SHA-256 on 2026-12-16 was
`e629e4e4269f053e198d5269a84b80547238ab15341c7048a1ef84c6aba3b180`.
No permission for a live or holdout study follows from this review.

## Archive details

HEL's internal `candidate_harness_sha` uses its native file-content digest.
Both arms' `harness_sha256` fields use the protocol tree digest. These are
two hash schemes for the same staged files. Compare protocol digests across
arms. The archived replay also checks the exact decimal sum of the simulated
cost receipts, since the pinned reducer's floating-point sum can vary by a
last-place bit across Python hash seeds.
