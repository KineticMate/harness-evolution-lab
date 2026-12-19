# Product Search · which leader should survive?

**Keep G1 for further offline work.** On 60 new requests, the filter
selected by the family check passed 56, versus 42 with the installed filter.
It fixed 14 requests, broke none and preserved every previously covered
product group. The paired difference was +23.3 percentage points
(95% family bootstrap interval +11.7 to +36.7). All 14 fixes came from
explicit exclusions. The installed harness remains unchanged.

The four controllers used the same deterministic catalog and started from
the same unfiltered G0. They searched 237 known requests. After the raw
leaders were frozen, a separate check used those requests as regression
anchors and 60 earlier DEV requests as a validation panel. Only then did
the evaluator open 60 new [requests](queries.json) from 30 paired
families. The new data are synthetic, use the same catalog and are now
exposed DEV. The [frozen method](method.md) explains the independent
authoring, splits, budgets, edits, bootstrap and limits.

## Every generation

Mean strict successes out of 60 across five search seeds. These are the
actual optimizer leaders. The fixed baseline stops after G2. Adaptive
stopped before G5 on one seed. Later entries retain a stopped leader.

| Generation | Fixed | HEL Hybrid | HEL Adaptive | GEAR GEPA |
|---|---:|---:|---:|---:|
| G0 | 40 | 40 | 40 | 40 |
| G1 | 42 | 56 | 56 | 56 |
| G2 | 42 | 55 | 55 | 55 |
| G3 | 42 | 55 | 55.8 | 55 |
| G4 | 42 | 55.2 | 55.2 | 55 |
| G5 | 42 | 55 | 55.2 | 55 |
| Optimization executions, all seeds | 3,555 | 11,235 | 9,880 | 10,972 |

All three searches had the same filter, rewrite and ranker in their menus.
G1 accepted the same ties-preserving filter in all 15 trials. Later
search paths differed. The G5 gap between HEL Adaptive and GEAR is
+0.33 points (95% interval −5.33 to +6.00). The experiment cannot
distinguish their search quality. GEAR ran the pinned upstream GEPA
optimizer with a local proposal planner. All methods used a fixed
catalog executor and shared policy edits. The gain over Fixed cannot
isolate the benefit of evolution.

## P9 · how much the safeguard helped

The [decision rule](../../../hel/evolution/family_gate.py) vetoes harm even
on previously failed requests. It requires strict improvements on two or
more validation families with a positive net after removing any one family.
Its decision for a generation depends only on that trial's prefix.
The installed filter is the fallback starting in G1. The original unfiltered
G0 is shown unchanged. This check is applied to all four arms for comparison.

| Outcome | Fixed | HEL Hybrid | HEL Adaptive | GEAR GEPA |
|---|---:|---:|---:|---:|
| Accepted G0 / 60 | 40 | 40 | 40 | 40 |
| Accepted G1, G2, G3, G4 and G5, each / 60 | 42 | 56 | 56 | 56 |
| Previous panel, out-of-fold G5 raw / 60 | 26 | 42.8 | 42.2 | 43 |
| Previous panel, out-of-fold G5 accepted / 60 | 26 | 42 | 42 | 42 |
| Fresh G5 groups lost vs installed, raw mean | 0 | 2.8 | 5.4 | 2 |
| Fresh G5 groups lost vs installed, accepted | 0 | 0 | 0 | 0 |

All five folds made the same final choice per arm. The extra rewrite
gained eleven training successes over the protected filter, but won on
only one panel family. The gate held it back. Some later leaders also
lost covered groups. Inspect the [decisions, votes and withheld
folds](gate.json) and [all 120 rows](results.csv). Repeated holds of the
same candidate are correlated. There were only 14 distinct harness hashes
across the leaders and controls.

The rule sacrificed up to one success on the earlier panel. On the new
set it recovered 0.8–1.0 mean successes for the three searches. All
three paired intervals for the effect on success include zero. The
clearest result is preservation of previously covered groups on this
sample. A fixed rule of always keeping G1 would have produced the same
fresh result here.

## P7 and P8 · what changed in the executor

[P7](../../../hel/adapters/search/contextual.py) limits novel expansion terms
by the trigger's local clause in compound requests. Short single requests
keep their vocabulary. The filter also preserves equally strong matches
when positive evidence ties. [P8](../../../hel/adapters/search/intent_rank.py)
allows a lower-ranked product into the top five if it covers a missing
clause while preserving represented query tokens. Neither policy reads gold
judgments. Lexical coverage is a proxy for product relevance.

| Direct control | Pass / 60 | Exclusions / 20 | Broad / 20 | Two or more / 20 | All three / 20 |
|---|---:|---:|---:|---:|---:|
| Installed filter | 42 | 3 | 20 | 19 | 13 |
| P6 filter only | 57 | 18 | 20 | 19 | 13 |
| P6 filter and rewrite | 56 | 18 | 20 | 18 | 12 |
| Filter preserving ties (G1) | 56 | 17 | 20 | 19 | 13 |
| G1 with unconditional rewrite | 55 | 17 | 20 | 18 | 12 |
| G1 with focused rewrite | 55 | 17 | 20 | 18 | 12 |
| G1 with unconditional rewrite and P8 | 57 | 17 | 20 | 20 | 12 |
| G1 with focused rewrite and P8 | 57 | 17 | 20 | 20 | 12 |

These are separate frozen controls, never candidates selected using fresh
grades. The P6 filter alone also reached 57 here, but had already dropped
one relevant group in the earlier panel. Preserving ties kept that group
and let one additional forbidden product through on the new set. The
focused rewrite had zero incremental passes over unconditional expansion.
The ranker recovered two passes on top of either rewrite (95% interval
0 to +8.3 points), with no increase in full three-item completion.

For a paperback shipment, G1 returned the envelope, the label roll and
the orientation arrows. The rewrite expanded *mail* into *poly*, *mailer*
and *bag*, displacing the last two products. P8 returned the label roll,
so the request passed despite losing the arrows. On a framed-print
request P8 also recovered a missing invoice pouch. Across all requests
the combined policy traded one group for another. It failed the
predeclared coverage test against the installed filter despite passing
57/60. See the [replayed top five](diagnosis.json).

There is little headroom in candidate retrieval here. The installed
policy already retrieved 99/100 relevant groups before ranking. The
broad/vocabulary subset also accepts any member of a group, even where
some phrasings ask to compare several options. A post-run sensitivity
check found all listed alternatives in 16/20 for every control. Some
alternatives are substitutes, so this stricter count is diagnostic only.

## Accounting and reproduction

35,642 optimizer executions + 4,158 known-query replays for the gate +
7,200 fresh checkpoint executions + 480 fresh controls = **47,480 offline
executions and USD 0 in model API fees**. These counts exclude the existing
P6 discovery archive, software tests, development probes and diagnostic
replays. The [protocol](protocol.json) pins inputs and sources. The
[summary](summary.json) includes raw comparisons, paired intervals and
gate effects. See also the [raw locks](locked.json), [trial
receipts](trials.json), [gate rankings](gate-grades.jsonl), [fresh
rankings](fresh-grades.jsonl) and [pre-ranking pools](pools.json).

On this revision with development dependencies installed, regrade
the compact archive and optionally replay the eight direct controls
(480 additional local evaluations).

```sh
python docs/research/product-families/check.py
python docs/research/product-families/diagnose.py
```

The archive deduplicates fresh results by harness hash after checking
identical outcomes. Its checker recomputes grades and decisions. It
cannot authenticate chronology. For a full rerun use a fresh output
directory on macOS and GEAR at `8759626a91fbaf8955696489fff9e57427032d6a`.
The full audit also checks the trial-local execution ledgers and menus.

```sh
python -m scripts.run_families --gear "$GEAR_ROOT" --out artifacts/family-repeat \
  --pin 89ab3d119be3b71af75925e40f1677e41533da6be4246ce0c4c6006d01400cae
python -m scripts.run_families --audit artifacts/family-repeat
```

The previous P6 archive checker pins its own source at `9722f7c`.
