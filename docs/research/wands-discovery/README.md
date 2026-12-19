# P10–P12 · Does HEL discover when to split a search?

**HEL Hybrid found all three requested products on 31% of lists. Removing
the option to split the query reduced this to 5.7%.** The paired difference
was +25.3 percentage points (descriptive 95% family bootstrap interval
+15.3 to +36.3). The installed harness stays in place. Splitting sometimes
removed a previously covered item from an incomplete list.

[Protocol](method.md) · [150 checkpoints](results.csv) · [52 initial probes](probes.csv) ·
[Summary and intervals](summary.json) · [Boundary diagnostic](boundaries.json)

## Every generation

Mean number of complete lists out of 60 across five seeds. Every cell uses
the optimizer's raw checkpoint. One displayed product judged Exact for
each of three distinct requests must fit into the same five visible slots.
All three requests come from the [WANDS archive](../product-external/README.md).
The list composition and wording are synthetic.

| Generation | Fixed | HEL Hybrid | HEL Adaptive | GEAR GEPA | Hybrid without split |
|---|---:|---:|---:|---:|---:|
| G0 | 3 | 3 | 3 | 3 | 3 |
| G1 | 3 | 18 | 18 | 18 | 3.8 |
| G2 | 3 | 18.4 | 18.4 | 18.4 | 3.6 |
| G3 | 3 | 18.4 | 18.4 | 18.6 | 3.8 |
| G4 | 3 | 18.6 | 18.4 | 18.6 | 3.8 |
| G5 | 3 | 18.6 | 18.4 | 18.6 | 3.4 |

Fixed finished at G2. Adaptive stopped at G3 on one seed and G4 on four.
Later cells carry the final checkpoint. Hybrid's five G5 counts were
19, 19, 18, 19 and 18. GEAR's were 18, 18, 19, 19 and 19. The post hoc
paired G5 difference was zero with a 95% interval of −3.3 to +3.3 points.
GEAR used its upstream GEPA search controller with the same HEL proposer.
This experiment cannot establish the quality of GEAR's own proposal system.

### Where the improvement came from

On 24 diagnostic triples and 24 single controls, 33 of 96 requested groups
had no Exact product in any tool response. Another 12 were present in a pool
and lost before display. Missing candidates affected 20 families. This opened
27 execution edits alongside 25 other changes. The strongest punctuation
plan completed six additional requests, lost none and covered 19 more groups.
The strongest single-lookup alternative gained two successes and lost two
groups on net. No generation specified a winning action.

In G1 all three search controllers chose punctuation splitting and round-robin
merging. The three-call and four-call caps tied on the diagnostic inputs.
All 15 choices shared the same initial proposals within each seed. The G5
Hybrid improvement over G1 was only +1 point (post hoc 95% interval −2.7
to +5.7). The experiment supports choosing a supplied operation from traces.
It provides little evidence for additional gains from a long search.

| G5 on the same families | Complete / 60 | Items covered / 180 | Single hits / 180 | Calls per list | Archived wording / 60 |
|---|---:|---:|---:|---:|---:|
| Fixed | 3 | 76 | 148 | 1 | 3 |
| HEL Hybrid | 18.6 | 114 | 146.6 | 2.35 | 23 |
| HEL Adaptive | 18.4 | 113.4 | 146.6 | 2.35 | 23 |
| GEAR GEPA | 18.6 | 117.6 | 146.8 | 2.61 | 22.4 |
| Hybrid without split | 3.4 | 80.4 | 149 | 1 | 3.4 |

Compared with G0, Hybrid reduced missing candidates from 81 to 37.2 of 180.
Losses after candidate retrieval rose from 23 to 28.8. The two effects give
38 more covered items in total. Hybrid lost an average of 3.4 individual
groups previously covered by G0. No previously complete list became incomplete.
Across all 480 single queries, G5 Hybrid averaged 308.4 hits versus 308 for
Fixed and 310 for unfiltered G0. This broader check overlaps development
data and includes 101 queries without an available Exact judgment.

### Why the release check rejected the edits

The independent P9 check reviewed changed leaders against the installed filter.
None of 51 reviews passed, including repeated decisions on identical policies.
G1 Hybrid improved five of 12 validation families with no strict losses, but
six earlier DEV lists lost at least one covered group. The approved policy
therefore stayed at 3/60 complete lists and 148/180 single hits for every arm.
Deployment would require a change that preserves these earlier hits.

### Where it breaks

The G1 splitter executed multiple lookups on all 20 semicolon lists and all
20 lists written as short sentences. It completed 12 and six respectively.
On 20 lists joined with dashes and connecting words it ran just one lookup
and completed zero. These were different lists per wording. The raw between-
group gap may reflect different difficulty.

A [post hoc replay](boundaries.py) used the original G0 single-query results
for the exact same 60 families. Supplying the true boundaries and interleaving
the ranked lists yielded 23 complete lists, including six of the 20 missed
dash cases. The union of the three top fives covered all requested items in
33 cases. A perfect selector over those 15 products could recover another
ten. The other 27 require improvements to the individual searches in this
replay. None of these diagnostics influenced policy selection.

## Search cost and verification

| Mean task exposures per seed | Controller | Additional discovery probes |
|---|---:|---:|
| Fixed | 180 | 0 |
| HEL Hybrid | 570 | 5,174.4 |
| HEL Adaptive | 412 | 4,896 |
| GEAR GEPA | 610.2 | 7,900.8 |
| Hybrid without split | 570 | 4,041.6 |

Each controller had a 960-task ceiling. Probes use a separate DEV panel and
dominate search cost. The ablation has fewer available edits and fewer probe
evaluations. It measures the effect of allowing the split search space with
its extra work. Physical counts across training, review and scoring were
53,457 agent runs, 85,923 local tool calls and 9,310 index computations after
deterministic caching. Setup, tests and the independent replay are separate.

The grader processed 17,160 rankings across 22 frozen policies. For G0 and
Fixed G5, the observed result pools and top-five order matched all 1,080
corresponding historical rows (480 singles and 60 archived lists per policy).
[Running HEL without the experiment caches](replay_check.py) also reproduced
264 sampled rankings and the five outcome and cost counts for each of 29
probes linking frozen policies. The 48 discovery tasks ran again for all 22
policies.

## What ran

The agent received a raw query and an opaque ID. Only the evaluator could
see product grades. [Diagnosis](../../../hel/evolution/search_diagnosis.py)
finds the first lost group in the recorded pools or the top five.
[HEL](../../../hel/evolution/execution_search.py) can introduce a plan when
multiple families lack candidates. It scores paired probes on discovery DEV
and sends three competing edits to each controller. The
[runtime](../../../hel/adapters/search/execution.py) supplies the operators.
Only data files in the harness mutation allowlist change during search.

The evaluator constructs all DEV fixtures in memory for consistency checks.
Search workers run in the macOS sandbox and cannot read those files.
Controllers see only the development interface. The evaluator writes a
policy lock before it scores any final query. This measures transfer within
the public DEV dataset, which was already used in the P9 transfer study.
The combined requests are constructed from actual Wayfair queries with known
Exact answers. They provide no evidence about checkout or order fulfillment.

## Reproduce locally

Use macOS, Python 3.11 with HEL development dependencies, and a clean
[GEAR checkout](https://github.com/rsi-gear/gear/tree/8759626a91fbaf8955696489fff9e57427032d6a)
in `GEAR_ROOT`. The WANDS preparation script retrieves pinned public data if
absent. Keep the two ignored ledger paths separate. The second command block
requires the archived P9 WANDS ledger, which the first block regenerates.
The runner refuses to overwrite a trial directory.

```sh
old=docs/research/product-external
prior=../hel-archive-p9
git worktree add --detach "$prior" 9d22424d09c4938879aa400da1ce966bbe5f93d8
(
cd "$prior"
python "$old/prepare.py"
cp "$old/method.md" "$old/frozen.json" artifacts/external/
python "$old/execute.py"
)
python "$old/prepare.py"
```

```sh
out=artifacts/wands/study
python -m scripts.run_wands
python -m scripts.run_wands --out "$out" --gear "$GEAR_ROOT" \
  --pin d13462faafb4ab46a97915035debe0670c4e4f27ef0cb2a2c3fd6bc5e9ed6cc1
python -m scripts.wands_audit --out "$out"
PYTHONPATH=. python docs/research/wands-discovery/report.py --out "$out" \
  --previous "$prior/artifacts/external/rankings.jsonl"
PYTHONPATH=. python docs/research/wands-discovery/replay_check.py --out "$out"
PYTHONPATH=. python docs/research/wands-discovery/boundaries.py --out "$out"
```

The [independent grader](../../../scripts/wands_audit.py) recomputes coverage
directly from ranked product IDs and WANDS Exact grades. It checks every
checkpoint, both raw and approved, and rejects incomplete or duplicated
rows. The [report](report.py) also checks the lock, ledger hashes and archived
rankings. All provider charges were USD 0.
