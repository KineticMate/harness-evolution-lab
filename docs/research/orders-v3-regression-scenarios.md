# Orders v3 and regression-scenario review

`orders-v3` is a new benchmark. It does not replace `orders-v1`, whose historical
release evidence remains tied to its original splits and fixture checksums. A prior
unrelated `orders-v2` study exists under `artifacts/studies`; this benchmark therefore
uses the distinct identifier `orders-v3`.

## Split boundaries

Each request type belongs to exactly one split.

| Split | Request types |
|---|---|
| DEV | duplicate charge, return refund |
| SELECTION | cancel and refund, status |
| SEALED | blocked cancel, unknown order, transient error |

The builder rejects a category assigned to two splits and rejects a normalized-template
match across splits. `status` and `unknown_order` now require a response tied to the
observed order state or not-found result, in addition to the no-write check. All v3
tasks reject repeated agent writes to the same record and writes outside the expected
scope.

## DEV-derived regression candidates

Run the generator only against a failed DEV run from `orders-v3`.

```bash
python scripts/generate_orders_regressions.py \
  --dataset orders-v3 --run RUN_ID --out artifacts/regression-review/RUN_ID
```

It checks the source task, fixture hash, failed score, and recorded checkpoints. It
emits retry, stale-read, concurrent-write and partial-refund variants. The generated
task input remains unchanged. Variation metadata stays outside the agent input.

The output contains `REVIEW.md` with a blocked promotion state. These candidates are
not written through `write_dataset`, do not enter SELECTION or SEALED, and need an
independent human review before any separate benchmark version is created.

The concurrent event comes from `World.concurrent_commit` and is labelled
`actor=concurrent, operation=concurrent_write`. State checks exclude only that exact
event shape from the agent-write allowance. Replay has no live tool calls. A checkpoint
fork counts the replayed prefix before applying a remaining perturbation.

## First public-split evaluation

On 2026-12-16 the checked-out orders harness `1c13d2d579be` passed 12/24
DEV scenarios and 24/24 SELECTION scenarios. All 12 DEV failures were duplicate
charges. The existing policy refunds the earliest captured payment. The new
benchmark expects the original payment to stand.

One offline round proposed refunding all but the first payment
(`3ec169a88f9c`). It passed 24/24 DEV tasks, then tied on SELECTION.
The gate returned NO_CHANGE. This split has no room for improvement over a
perfect SELECTION baseline. Keep the patch for review, preserve the current gate
and use a separately versioned, more challenging selection set for future work.

The generator reproduced four candidates from `run_fd563fd9baf5`. The current
harness passed the concurrent-write case and failed the other three. The proposed
patch passed all four. All eight replays matched with zero live calls. Each
case retained three to five checkpoints. These are DEV-derived checks only.
