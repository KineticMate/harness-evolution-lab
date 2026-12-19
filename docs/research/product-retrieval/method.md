# Preserving relevant results and recovering missing product groups

## Population and freeze

Start at commit bddfb50. Use only 117 search-v1 DEV tasks and two previously
exposed public sets of 60 each (237 requests in 99 families) for diagnosis,
synthesis, control design and development trials. The 60 new requests have
two phrasings per family. An independent author and reviewer used the same
synthetic catalog with no outcome feedback. The intended mix is 24 exclusions,
24 broad or vocabulary retrieval and 12 multi-product requests. Check for
overlap with the 237 known tasks and 50 public P14b tasks by ID, family ID,
normalized text and full relevance-plus-exclusion signature. No selection,
sealed data, paid provider or external production service.

Freeze the code, query bytes, catalog, parent and learned policies before search.
Lock every leader from all 20 trials before the evaluator parses new queries.
This is a local blinding protocol. The query bytes are public after the run.

## Discover on DEV

- Reproduce the historical vocabulary control from the pre-filter G0.
  Diagnose the checked-in filtered parent by measuring all single edits in
  the historical menu. Categorize consistent failures using the observed pool.
- For exclusions, test the supported old and newly induced boundary sets,
  widths 1, 2, 4 and 8, protecting either the strongest positive match or all
  equally strong matches. Favor dimensions, then other positive terms and
  break ties with fewer negative matches. When no evidence survives, avoid
  emptying an existing list. The runtime sees only request and returned fields.
  Require fixes in at least two persistent target families. Rank by target
  repairs, successes, fewer lost relevant IDs, fewer forbidden IDs and simplicity.
- Learn expansions for unknown terms using repeated DEV evidence. Also inspect
  known terms when a required group is absent from the returned pool after
  every standard edit. For such failed tasks, use a cue specific to one DEV
  family and a group supported by multiple phrasings. Prefer title terms
  common in the group and uncommon elsewhere. Give each missing group a turn.
  Test two widths and weights, with or without the historical vocabulary.
  Each group candidate may retract triggers active on harmful DEV examples
  once. Retest each unique retry.
- Evaluate every rewrite alone and with the filter. Require target repairs in
  two families, at least one group recovered in the tool results and no pool
  group loss on the protected parent. Favor repairs of persistent misses,
  then target wins, total successes, fewer lost IDs, more pool recoveries and
  shorter edits. Never optimize from fresh outcomes.
- The verifier rejects binary losses, new forbidden IDs, extra tool calls,
  any lost previously covered top-five group and new empty lists, per task.
  Individual ID changes within a covered group remain visible separately.
  Require a strict gain and an isolated parent → edit → parent replay for
  filter, rewrite alone and rewrite on filter. Never modify the installed
  harness. Final discovery budget is 26,000 physical adapter attempts.
  Development probes and tests are separate.

## Four search strategies

Same controls as [P5](../product-repair/method.md), with 237 DEV tasks.
G0 is search-agent-v0.1.0, before the original filter. Fixed applies that
filter in G1 and the original mined vocabulary in G2, then holds. HEL Hybrid
and HEL Adaptive use one finalist with nested samples 47, 118 and 237.
Adaptive allows up to 18 extra tie probes per round and stops on two rounds
with a combined gain below one percentage point. GEAR runs upstream GEPA
8759626 with its original promotion logic and a local proposal planner.

Seeds 11, 29, 47, 71 and 97 run in separate macOS sandboxed controllers and
trial-local caches. Count each physical adapter attempt, including partial
evaluations. The per-trial cap is 2,700. All optimizers have three proposal
slots. In G1 reserve two for the existing and protected filters. In G2 reserve
one for the learned rewrite and one for the legacy vocabulary where legal.
Native proposals fill other slots. Controllers can reject any repair.
Later generations use the same legal menu. Keep the actual leaders, report
DEV coverage losses separately and prohibit automatic deployment.

## Outcomes

Evaluate 120 locked checkpoints plus seven direct controls on every request.
Recompute binary grades from top-five IDs. Inspect returned pools of up to
20 items from the same executions. The main contrast compares both repairs
to the existing filtered base. Isolate protection by toggling only protection
on the previous P5 candidate. Compare the newly learned filter to P5 and
to base. Isolate retrieval by comparing joint to guarded and to guarded plus
legacy vocabulary. Also evaluate retrieval alone against base.

Require a positive lower bound for the paired 95% family bootstrap interval,
no lost successes or groups, no new forbidden IDs and no newly empty lists.
Report the number of relevant groups retrieved before ranking separately.
A claim of improved retrieval on fresh tasks needs more groups found,
without lost groups, plus a gain in strict success. Individual ID losses
within groups must be reported. Secondary comparisons use G5 against fixed
and GEPA. No selection based on fresh scores. Average the five seeds within
tasks before resampling the 30 equal-size families 10,000 times with seed
1729. Intervals are pointwise. One catalog cannot establish external transfer.
