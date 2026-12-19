# P13–P15 · Transfer to new formulations

This is a fixed offline DEV comparison. The input files and search sources
are hashed before optimization. Use the same 42,994-product WANDS index,
Exact judgments, triples, families and controller seeds as
[the prior run](../wands-discovery/method.md). No live models or promotion.
The old families are exposed. A separate author supplies 60 new wordings,
20 in each of three groups. They are read by the scorer only after all
controller decisions and reference hashes have been locked.

## Changes

P13 adds coordination and clause segmentation with a conservative fallback
for attributes, measurements and negation. Another option also uses
co-occurrence in catalog titles and categories to test unmarked boundaries.
A catalog check uses the full-query lookup and reserves the remaining calls
for fragments. No task IDs or graded products inform the plan.

P14 compares adaptive fusion, a protected variant that also considers the
original search, and the previous operators. The total limit is four calls
and five visible items. A protected slot is a retrieval heuristic, not a
guarantee of relevance. Keep the P9 veto against the installed policy.

Use the same 24 probe families, 30 search families and 12 promotion families
as P12. On the first two panels rotate DEV wording across archived lists,
coordinated needs, additive phrases and short sentences, one per triple.
Keep the single controls intact. The veto checks the original 54 families
and their additional development wordings as anchors. Only the original 12
validation families vote. Score raw leaders and gated choices separately.

P15 starts from six whole probe families selected by ID hash. Keep eight
diverse alternatives for full discovery, then shortlist three by the existing
paired ranking. Compare actual unique probe exposures per trial to evaluating
the same menus in full, without assuming the latter would pick the same path.
Stop HEL after two consecutive rounds without a positive DEV gain. Carry
the last checkpoint forward. GEAR retains its upstream GEPA stopping and
selection contract. All controllers have the same maximum of 960 controller
exposures. Report discovery separately. Fixed replays the prior two changes.

## Endpoints and stopping

Run five seeds (11, 29, 47, 71, 97) from unfiltered G0 through G5 on Fixed,
HEL Hybrid, HEL Adaptive and GEAR GEPA (8759626). The search controllers
share a proposer. An additional matched Hybrid control excludes both new
split operators but retains the new merges, wording and budgets. Replay
P12 Hybrid G5 on the new wording. Compare six preset policies on G0 to
isolate the split and merge mechanisms. Presets never enter controller
decisions as forced choices.

The primary outcome is mean complete triples out of 60 in the fresh wording
panel. Estimate paired differences over families after averaging seeds,
10,000 resamples with seed 1729. The main mechanism test is Hybrid G5 versus
the matched control. Also report the archived wording, P12 evaluation panel,
180 constituent singles, and 480 overlapping descriptive singles. Count
tool calls and missing groups. An unjudged item receives no credit.
The synthetic combinations do not measure orders or conversion.

Stop after this comparison, including null results. Report support for P13
only if its matched interval excludes zero in the positive direction. Check
the release veto separately. Keep the installed configuration untouched.
