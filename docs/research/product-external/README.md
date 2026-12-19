# Product Search · external transfer of P9

**The improvement on the source catalog did not carry over to Wayfair.**
HEL Adaptive's last raw leader averaged 311.4 confirmed hits across 480
real queries. Fixed achieved 308. The paired difference was +0.71 percentage
points, with a descriptive 95% interval from −0.61 to +2.11. The policy
chosen by the source gate scored 306. Keep the installation unchanged.

[All 240 raw and selected scores](results.csv) · [metrics and intervals](summary.json) ·
[WANDS protocol](method.md) · [order protocol](orders.md) · [frozen policies](frozen.json)

## Scope

We reran the original [P9 study](../product-families/README.md) with its
four controllers, seeds 11, 29, 47, 71 and 97, 237 source training requests
and 60 source validation requests. The raw lock and all acceptance decisions
matched the archive byte for byte. The nine distinct policies recovered from
the archive and from the rerun also matched. GEAR used its pinned GEPA loop
with a local planner. HEL source code, harnesses and proposal scripts stayed
at `c2f5f09`. External data never entered training or promotion. This tests
transport of prior decisions. Learning on a new store is a separate question.

## Wayfair

[Wayfair describes how it sampled historical customer queries](https://www.aboutwayfair.com/careers/tech-blog/wayfair-releases-wands-the-largest-and-richest-publicly-available-dataset-for-e-commerce-product-search-relevance).
We searched all 42,994 products in [WANDS](https://github.com/wayfair/WANDS/tree/3b74dcf4ba29ab8ff3e6a50b5b09fc627cb882b5/dataset)
for every input. An Exact hit requires a product judged Exact in the first
five. Of 233,448 annotations, 231,873 query/product pairs were distinct.
We excluded 14 pairs with conflicting grades. Unjudged results earn no
credit and remain unknown. For the gate's selected search policy, 300 of
2,386 returned slots were unjudged. Three queries had TSV quoting artifacts.
Parsing them with standard quoting gave the same HEL tokens.

Each cell gives mean **Exact hits / complete three-item lists** with
denominators 480 and 126 respectively. The two workloads overlap and
must not be added. These are the raw checkpoint results.

| Generation | Fixed | HEL Hybrid | HEL Adaptive | GEAR GEPA |
|---|---:|---:|---:|---:|
| G0 | 310 / 4 | 310 / 4 | 310 / 4 | 310 / 4 |
| G1 | 308 / 4 | 306 / 4 | 306 / 4 | 306 / 4 |
| G2 | 308 / 4 | 305 / 4 | 305 / 4 | 305 / 4 |
| G3 | 308 / 4 | 305 / 4 | 311.4 / 3.2 | 305 / 4 |
| G4 | 308 / 4 | 306.6 / 3.8 | 311.4 / 3.2 | 305 / 4 |
| G5 | 308 / 4 | 306.6 / 3.8 | 311.4 / 3.2 | 305 / 4 |

After source gating, the G0 row stays unchanged and G1 through G5 each
match the G1 row. All three searches chose the same G1 policy. Fixed
stopped after G2. One Adaptive trial stopped after G4. Stopped arms carry
their leader. The intervals use 10,000 paired resamples of the 189 Wayfair
query classes after averaging seeds within each query.

| Raw G5 | Exact hits / 480 | Exact hits / 379 eligible | Exact or Partial / 480 | Change vs Fixed, pp (95% interval) |
|---|---:|---:|---:|---:|
| Fixed | 308 | 81.3% | 452 | reference |
| HEL Hybrid | 306.6 | 80.9% | 451.2 | −0.29 [−1.10, +0.34] |
| HEL Adaptive | 311.4 | 82.2% | 452 | +0.71 [−0.61, +2.11] |
| GEAR GEPA | 305 | 80.5% | 451 | −0.63 [−1.42, 0.00] |

101 queries had no confirmed Exact anywhere in the judgments. Among the
remaining 379, the selected G1 policy had an Exact candidate in the first
20 for 340 queries. It surfaced one in the top five for 306. That leaves
39 without a confirmed candidate and 34 lost downstream.

### Completeness on constructed lists

We joined 378 original queries into 126 triples with disjoint Exact targets
within each triple. The queries are real. The groupings are synthetic.
WANDS records relevance judgments and has no customer order link.

| Selected G1 search policy | Complete / 126 | Requested lines found / 378 |
|---|---:|---:|
| One combined request, top five | 4 | 154 |
| Three searches merged into five slots | 49 | 272 |
| Three searches, five slots each | 69 | 305 |

The combined workload returned zero, one, two or three requested groups
on 12, 78, 32 and 4 lists respectively. Only 16 lists had all three in
the original candidate pool. Reordering those candidates alone could
recover at most 12 additional complete lists under the same labels.

The five-slot merge is a **post-run diagnostic**. It uses existing separate
search results, with the original component boundaries known. Take one
result per query in round-robin order until five distinct products are
visible. The two cyclic rotations gave 46 and 47 complete lists. The
default order gained 45 complete lists and lost none. Fixed also reached
49. This comparison spends three searches instead of one and supplies
perfect boundaries. HEL has no new automatic decomposition capability.

### First observed errors

We [replayed five losses](losses.json) in pairs with the native tool.
The original filter took *slip* and *resin* as excluded words in queries
33 and 268. G1 interpreted *out* inside *pull out* as an exclusion in
queries 41 and 244. The candidate pools were unchanged but the filter
removed four and three visible products, respectively. G2 added *pen*
and *pencil* to a writing-desk query (391), changing its candidate pool.
These examples explain the early declines. No policy was changed after
seeing them.

## Diginetica · actual purchases

The [Stanford STAR mirror of 4DBInfer](https://huggingface.co/datasets/stanford-star/dbinfer/blob/main/dbinfer-diginetica/README.md)
contains linked session, query-token and purchase tables. We searched
184,047 anonymized product names using only pre-purchase query tokens.
We retained 201 single-order sessions with 271 searches and 488 distinct
order lines. The order sizes were 137 pairs, 47 triples, 12 fours and
5 fives. There were 195 distinct input strings across the 201 sessions.

**All arms and generations** returned 2/488 purchased lines, at least
one bought SKU for 2/201 orders, and 0/201 complete orders. Of 201
requests, 154 had nonempty results. Only six purchased lines shared
even one token with their prior searches, and no order had such overlap
for every line. Full recovery had a zero lexical ceiling for these
policies. This set cannot discriminate complete-order performance. The
session link does not establish that each search caused a purchase.
The source also has missing query references, filtered by an inner join.
No customer identities or purchase labels entered the executor.

## Verification

The source rerun counted 47,480 local evaluations. For the external
workloads 606 + 201 inputs times nine distinct hashes gave **7,263
agent executions**. The executor reused identical full tool arguments
within a single input, yielding 1,856 + 603 full native catalog scans.
On two inputs per workload we also checked 36 uncached executions.
Trace diagnostics, checkpoint recovery and software tests are separate.
No provider was called. API charges were USD 0.

The [WANDS lock](wands-lock.json) and [Diginetica lock](orders-lock.json)
record code, input and configuration hashes. The local raw ledgers
under `artifacts/external` are ignored by Git. The repository records
aggregates, ranking hashes and scripts to regenerate the ledgers.

From this revision, use a fresh worktree, Python 3.11 with the HEL dev
dependencies, and DuckDB 1.4.4 for the order tables. Data preparation
downloads the pinned public files. Ranking then runs locally. The runner
refuses to overwrite a shard. For a fresh rerun of the source optimizers
use macOS and GEAR `8759626a91fbaf8955696489fff9e57427032d6a`.

```sh
study=docs/research/product-external
work=artifacts/external
python "$study/prepare.py"
python "$study/orders.py"
cp "$study/method.md" "$work/method.md"
cp "$study/frozen.json" "$work/frozen.json"
python "$study/execute.py"
python "$study/execute.py" --folder "$work/orders"
python "$study/analyze.py"
python "$study/trace_losses.py"
python "$study/test_oracle.py"

# Optional independent source rerun
python "$study/freeze.py" --mode rerun --gear "$GEAR_ROOT" --output "$work/frozen-rerun.json"
cmp "$work/frozen-rerun.json" "$study/frozen.json"
```
