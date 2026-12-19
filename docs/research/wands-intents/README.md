# When should a product search agent split a request?

**Keep the installed policy.** On 60 reformulated WANDS lists, the previous
Hybrid G5 completed 3.4 on average. The new Hybrid G5 completed 14.8.
Keeping the previous split operators and changing the rest of the experiment
still yielded 13.8. The incremental gain from making the new operators
available was **1.7 percentage points** (paired 95% interval −3.0 to +6.7).
This misses the [predeclared criterion](method.md) for supporting P13.

## What HEL selected

The execution policy determines when to split, which catalog searches to
run and how to fill five slots. We supplied the operators. HEL chose among
them using outcomes on development tasks. Retrieval used a fixed index of
42,994 products. The experiment ran offline with no model calls.

Each list combines three historical Wayfair queries. A complete answer
contains at least one product graded Exact for each of the three disjoint
groups in the top five. These are synthetic lists with new wording drawn
from previously studied families. This measures transfer across phrasing
within WANDS. It cannot estimate purchases or performance on another shop.

| Raw leader, complete lists out of 60 | G0 | G1 | G2 | G3 | G4 | G5 |
|---|---:|---:|---:|---:|---:|---:|
| Fixed | 1 | 1 | 1 | 1 | 1 | 1 |
| HEL Hybrid | 1 | 15.2 | 15.2 | 14.8 | 14.8 | 14.8 |
| HEL Adaptive | 1 | 12.2 | 15.8 | 15.4 | 15.4 | 15.4 |
| GEAR GEPA | 1 | 16 | 16.4 | 16.2 | 16.2 | 16.2 |
| Hybrid with previous splitters | 1 | 13 | 13 | 13.6 | 13.8 | 13.8 |

Values average five seeds. A stopped run carries its last policy forward.
Fixed applies two preselected edits. The optimization arms share a proposal
engine, including the upstream GEPA controller. The last row is a matched
control with both new split operators disabled. All controller choices were
locked before the evaluator scored the new wording. Intervals use 10,000
paired bootstrap samples of the 60 families, averaging seeds within each.

## What the controls tell us

**P13 · Recognizing several requests.** All five Hybrid trials selected the
[clause parser](../../../hel/adapters/search/intent_segments.py) in G1.
All 15 G5 leaders across the three search controllers used it. None chose
the [catalog alternative](../../../hel/adapters/search/catalog_intents.py)
at G5. Across the new wording panel the full change from P12 Hybrid to
current Hybrid was +19.0 points (95% interval +9.7 to +29.0). The run also
changed development wording, merging and search budgets. The matched control
above isolates access to the new splitters.

| New wording group | Three intact parts, parser capped at three | Hybrid G5 complete |
|---|---:|---:|
| Explicit coordination | 18/20 | 10.8/20 |
| Sentences | 13/20 | 3.6/20 |
| At least one implicit boundary | 0/20 | 0.4/20 |

The [structural check](segments.json) requires each original query's tokens
in order within the corresponding predicted fragment. The groups contain
different lists. This check is descriptive and independent of the leader's
chosen limit. On the [earlier evaluation wording](../wands-discovery/README.md)
Hybrid G5 moved from 18.6 to 20 complete lists. On the original constituent
singles, Hybrid G5 had 146.6/180 hits compared with 148/180 for Fixed.

**P14 · Protecting coverage.** The [merge operators](../../../hel/adapters/search/protected_merge.py)
can reserve a result for each fragment and use the original query as an
additional source. Hybrid G5 covered 109.8 of 180 groups in 151 searches
per 60 lists. For 34.4 groups no Exact item reached any retrieved pool.
For another 35.8, the final ranking dropped all Exact items. Among six
diagnostic presets, the clause parser with round-robin merge scored highest
at 17/60. The two new merges paired with that parser each scored 16/60.
The best preset is a descriptive maximum over six choices.

**P15 · Spending fewer probes.** [Screening](../../../hel/evolution/probe_budget.py)
starts on six whole families. Up to eight finalists face all 24 families,
then up to three choices reach the controller. Hybrid used 2,911.2 logical
probe evaluations per seed against 7,555.2 for fully evaluating the same
visited menus, a 61.5% reduction. That comparison holds menus fixed.
A full search could visit other menus. Controller evaluations averaged
488.4 separately. Hybrid G5 versus G1 was −0.7 points (−4.7 to +2.7).
This run provides little reason to keep adding generations.

## Release and verification

**No candidate passed in 58 reviews**, counting repeated policies across
seeds and including the control. In 48 reviews a previously covered group
was lost. Ten Fixed reviews lacked support. Nine reviews also flagged
regressions. Each first-round Hybrid leader had a net gain of four or five on
the 12 validation families while losing a group on ten development requests,
including alternate wordings. The approved policy stayed at 1/60 throughout.

The full comparison used 47,241 physical executions, 84,157 local tool calls
and 8,394 uncached index scans. API cost was USD 0. See the [150 checkpoints](results.csv),
[summary and intervals](summary.json) and [replay counts](replay-check.json).
The [independent grader](../../../scripts/intents_audit.py) recomputed
grades from 26,880 ranking rows. Its first pass incorrectly required
distinct policy hashes for all five reference positions. We corrected that
assumption for repeated policies, preserved the five-position and unique
ranking checks and reran grading against the same locked ledger. No search
or ranking changed. All 6,240 shared historical rows matched and 96 uncached
replays matched their recorded rankings and retrieval pools.

## Reproduce

Use Python 3.11 with the HEL development dependencies on macOS and a clean
[GEAR checkout](https://github.com/rsi-gear/gear/tree/8759626a91fbaf8955696489fff9e57427032d6a)
at `GEAR_ROOT`. Preparation downloads the pinned public WANDS files if
absent. The runner requires a fresh output directory.

```sh
python docs/research/product-external/prepare.py
out=artifacts/wands/intents
python -m scripts.run_intents --gear "$GEAR_ROOT" --out "$out" \
  --pin 42dff901bef71f5948f632493436cf657de8d916bcf145b58c32bf19150ff7e7
PYTHONPATH=. python docs/research/wands-intents/report.py --out "$out"
PYTHONPATH=. python docs/research/wands-intents/check.py --out "$out"
PYTHONPATH=. python docs/research/wands-intents/segments.py
```

For the optional historical overlap check, add `--prior /path/to/old/rankings.jsonl`
to the replay command. The archived ledger came from the
[P12 protocol](../wands-discovery/README.md) at commit `86e81cc`.
