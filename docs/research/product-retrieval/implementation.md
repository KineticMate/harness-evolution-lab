# How HEL chose the two edits

The [earlier study](../product-repair/README.md) found that a failed request
could lose its only relevant result and keep the same zero score. Its two
exposed query sets and the original DEV fixture now form 237 development
requests in 99 families. These data are in-sample.

## A filter that can retain a conflicting match

The [trace diagnosis](proof/diagnosis.json) found 34 failures that survived
every standard one-step edit. It classified 23 as exclusion failures, nine
as missing products before ranking and two as ranking misses. The filter
generator tried 16 alternatives. The [winner](proof/filter.yaml) retained
the strongest positive match before removing negative matches, giving
extra weight to dimensions and preferring fewer negative matches in a tie.
It learned seven boundaries and a four-token scope from known examples.

For example, the word *bag* can occur on both a wanted mailer in one size
and the rejected size. The [runtime](../../../hel/adapters/search/agent.py)
sees the request and product fields returned by the tool. A tool score,
product identifier or desired answer is never used as a relevance label.
The learned words include broad cues such as *out*, so unrelated usage can
still trigger this rule. This is a bounded heuristic.

## A query rewrite that retracts its own harmful triggers

The [unknown-term learner](../../../hel/evolution/retrieval_induction.py)
finds terms with zero document frequency and looks for repeated evidence in
missed items. During development its safe rewrite repaired four vocabulary
requests while missing all nine persistent retrieval cases. Several failing
requests used only known words.

The [group learner](../../../hel/evolution/group_retrieval.py) handles that
second case. For a missed group supported by multiple phrasings it can learn
an anchor seen only in one intent family. It ranks candidate terms by their
frequency in that group relative to the whole catalog. It then interleaves
terms from different groups. A trigger itself can come from one phrasing.
This makes unseen phrasing a real test of the method.

The [discovery run](proof/retrieval.json) evaluated 28 rewrite variants,
including eight retries, both alone and on the guarded filter. The first
version of the eventual winner scored 219/237 but lost two successes and
six previously covered groups. HEL removed seven new triggers active on
harmful examples and retested the smaller rule set. It still scored 219/237,
now with zero lost successes and zero lost groups. The accepted
[rewrite](proof/rewrite.yaml) also includes terms from the existing
[vocabulary control](proof/stock.yaml). A different candidate scored
220/237 but repaired three persistent misses instead of four. The objective
gave priority to the persistent errors.

## Replay on known tasks

| Policy | Strict successes / 237 | Lost groups vs base | Lost relevant IDs | Newly empty lists |
|---|---:|---:|---:|---:|
| Existing filtered base | 167 | 0 | 0 | 0 |
| Previous P5 policy | 189 | 7 | 7 | 4 |
| Previous policy with protection only | 196 | 0 | 0 | 0 |
| Newly learned guarded filter | 208 | 0 | 0 | 0 |
| New retrieval alone | 178 | 0 | 3 | 0 |
| Guarded filter and existing vocabulary | 217 | 0 | 2 | 0 |
| Guarded filter and new retrieval | 219 | 0 | 3 | 0 |

The filter repaired 20 of the 23 persistent exclusion cases. The new
retrieval edit recovered 12 previously missing groups in the catalog tool
pool, from 326 to 338 of 353, and repaired 4 of 9 persistent retrieval cases.
Three relevant IDs fell out of one result list with another acceptable item
in the same group. The [independent verifier](../../../hel/evolution/repair_verifier.py)
protects group coverage and records that ID churn separately. All three
checks restored the parent's files and outputs, with no additional catalog
calls per task. See the [filter](proof/filter-check/receipt.json),
[retrieval](proof/alone-check/receipt.json) and [combined](proof/both-check/receipt.json)
receipts and [seven-control replay](dev-replay.json).

Engineers specified the algorithms, candidate limits, score, failure
categories and verification gates. HEL selected the terms, phase-specific
settings and winning policies from measured DEV evidence. The executor is
deterministic. No model was trained and no code was generated at runtime.
