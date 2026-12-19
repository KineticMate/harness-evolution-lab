# Product Search on 60 fresh queries

**Keep the fixed control for this workload.** Every policy went from 44 to 45
successful queries out of 60. The adaptive HEL configuration used 10.4% fewer
training executions than current HEL and 7.3% fewer than GEAR. It still used
2.83 times the work of the fixed control. There is no evidence here of a
quality advantage over either control.

Five seeds repeated the same [30 two-query families](queries.md). These are
locally authored queries on an existing synthetic catalog. No model or paid
service participated. [Protocol](method.md) · [Per-seed CSV](results.csv) ·
[Paired comparisons](summary.json) · [Full list of proposals](proposals.jsonl)

**Baseline matters.** G0 is the frozen [historical fixture](../../../tests/fixtures/search-agent-v0.1.0/policies/constraints.yaml).
The [default search harness](../../../harnesses/search-agent/policies/constraints.yaml)
in this worktree already has the filter enabled. Its parsed policy equals G1.
The one repair is a gain over the historical fixture. There was no additional
binary gain over the policy already shipped in this checkout.

## What transferred

Each cell shows successes out of 60. All five seeds agree at every checkpoint.
The final column counts actual DEV executions over five runs including G0.

| Policy | G0 | G1 | G2 | G3 | G4 | G5 | DEV calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| Two fixed rules | 44 | 45 | 45 | 45 | 45 | 45 | 1,755 |
| HEL Hybrid, one finalist | 44 | 45 | 45 | 45 | 45 | 45 | 5,535 |
| HEL Adaptive, one finalist | 44 | 45 | 45 | 45 | 45 | 45 | 4,958 |
| GEAR GEPA | 44 | 45 | 45 | 45 | 45 | 45 | 5,346 |

The fixed policy applies the constraint filter, then the DEV-derived vocabulary
table. G3 through G5 repeat G2 with no more training. Each optimizer proposed
75 changes across five runs. The shared vocabulary limits what they can try.
The GEPA loop is upstream GEAR with a local rule planner.
The [staging adapter](../../../scripts/product_lab.py) sets its visible and
accounted budget to 1,200. The same cap applies to every trial.

G5 versus G0 had 1 repair, 0 regressions, 44 stable passes and 15 stable failures.
The paired family bootstrap gives +1.67 pp, 95% interval [0, +5] pp. At G5
all comparisons have identical binary observations. A zero-width empirical
bootstrap interval on this sample does not establish equivalence elsewhere.
All 20 controllers chose the constraint filter first and vocabulary expansion
second. The final adaptive and fixed lists differ on 17 of 60 queries despite
matching outcomes. The benefit over the unmodified harness comes entirely in G1.

### Why 15 queries still fail

At G5 all 28 exact-product and 16 multi-product requests pass. A multi-product
pass requires at least two of three groups. In an exploratory stricter count,
fixed found all three on 12 of 16, current HEL on 12 or 13 depending on seed,
and adaptive HEL and GEAR on 13 of 16. The published threshold is unchanged.

Only 1 of 16
exclusion requests passes. In all 15 failures the wanted item is present in
the top five alongside an excluded item. For adaptive HEL the wanted item even
ranks first in 14 of those failures. The gate correctly fails the whole result.

A post-run check of the [constraint parser](../../../hel/adapters/search/agent.py#L24)
on the final adaptive policy explains the split.

- Eight requests use wording such as “instead of” or “rather than”. No exclusion
  is extracted.
- Four requests use “not a …”. The parser extracts only the article “a”.
- In three further failures a single extracted token does not remove every
  unwanted product. Only “not ballpoint pens” fully removes the unwanted type.

For example, the query “lever arch file, not a ring binder” puts the right
product first and still includes three ring binders. The shared [edit
catalog](../../../scripts/p14b_actions.py#L74) can enable this filter. It has
no action to change how the parser captures a phrase. Reweighting ranking
fields can affect which products surface, but leaves that extraction rule intact.
This is a post-run diagnosis. These queries are now known and cannot serve
as unseen evidence for a parser change.

## What improved on DEV

Mean successes out of 117. These are selection data.

| Policy | G0 | G1 | G2 | G3 | G4 | G5 |
|---|---:|---:|---:|---:|---:|---:|
| Two fixed rules | 68 | 94 | 103 | 103 | 103 | 103 |
| HEL Hybrid | 68 | 94 | 103 | 104.2 | 104.2 | 104.2 |
| HEL Adaptive | 68 | 94 | 103 | 105 | 105 | 105 |
| GEAR GEPA | 68 | 94 | 103 | 103.4 | 105 | 105.4 |

After closing the experiment, [an extra audit](discarded.json) filled 2,150
unobserved DEV cells across 57 distinct harness hashes. It reused 4,519
previously observed deterministic cells. The best **available** score is the
best full DEV count among each arm's own proposals so far, including its
starting configuration. Adaptive HEL matched that value at 25/25 checkpoints,
current HEL at 18/25 and GEAR at 22/25. The fixed control matched 25/25 with
only two edits. Menus differ, so this diagnostic is not a head-to-head
estimate of filter quality. On a shared historical G3 menu, the
[regression test](../../../tests/test_product_lab.py) reproduces the original
103 versus 105 split with zero lost successes.

The adaptive arm spent its allowance of 18 additional pairs in 13 rounds. No such tie
was fully resolved. Four rounds kept a clearly superior candidate and nine
sent no finalist to full evaluation. All adaptive trials triggered the
two-round progress rule at G5, the last allowed round. **Early stopping saved
zero generations.** The savings came from partial evaluations and abstention.
This study changed proposal ranking and screening together.

## Reproduce the checks

From the repository root with development dependencies installed, run the
archive check offline. It recomputes grades from stored ranking IDs, checks
the CSV and rebuilds the paired statistics. Deterministic outputs are stored
once per harness SHA. The full run charged all 120 evaluations independently.

```sh
python docs/research/product-search/check.py
```

For a new local reproduction, use macOS and a clean GEAR checkout at
`8759626a91fbaf8955696489fff9e57427032d6a`. Set `GEAR_ROOT` to that path.
The sandbox denies network, writes and reading sibling data. The command
requires a new output directory. Its input pin covers the queries, protocol
and source files used for this run.

```sh
python -m scripts.run_product_search --gear "$GEAR_ROOT" \
  --out artifacts/search-repeat \
  --pin 29038b06c3d95f0ccccb8333029f2b4ce87a4eea9e14e1dbe2d9e3605f7e1df3
python -m scripts.run_product_search --audit artifacts/search-repeat
python -m scripts.audit_product_search artifacts/search-repeat
```

The main comparison charged 17,594 training and 7,200 validation executions.
The discarded-candidate audit ran separately after the lock. Total including
that audit is 26,944 executions, excluding unit tests. All dollar costs for
model APIs were zero. There was no SELECTION or sealed evaluation in the
comparison, no promotion and no release.

## Use the new switches

```sh
hel evolve --harness harnesses/search-agent --dataset search-v1 --objective quality \
  --proposer evidence-ranked --strategy adaptive --candidates 3 --keep 1 \
  --tie-pairs 18 --seed 71 --probe-dev
```

This runs one DEV probe with the CLI's native editable search policies.
In this checkout the shortlisted change raised DEV success by 6.84 pp,
but its simulated p95 latency rose to 1.18 times the baseline. The normal
limit of 1.10 blocked it before SELECTION. This separate CLI smoke test uses
the already filtered default harness and is outside the trial counts.
The experiment uses the broader shared menu in its isolated comparison
driver. For ordinary multi-round evolution, omit `--probe-dev` and add
`--rounds 5 --patience 2 --min-progress-pp 1`. The latter stops when
net DEV quality progress across the last two completed rounds falls below
one percentage point. Ordinary evolution retains the existing admission
and selection checks. The extra pair allowance is per round and defaults
to zero. Exact cutoff ties then leave the disputed places empty.
