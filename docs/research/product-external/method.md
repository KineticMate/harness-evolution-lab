# External transfer · locked before ranking

Keep the HEL source, harnesses and proposal logic at c2f5f09. Use the P9
raw leaders and full-panel choices for all four arms, five seeds, G0–G5.
Reproduce the 20 source trials independently. No external example can
influence any decision. This measures transfer of frozen configurations.
It does not measure learning on the target store.

Use all products and queries from Wayfair WANDS at revision
`3b74dcf4ba29ab8ff3e6a50b5b09fc627cb882b5`. The [converter](prepare.py)
maps product name, class, description and parsed features to the four
existing HEL fields. No reviews, query classes, ratings, logs or relevance
labels are product fields. Keep native product IDs. All products compete
in every lookup. Each search exposes five results at most. Use native
SearchAdapter, ToolGateway and catalog tool. Evaluate one run per distinct
harness hash and input. Reuse an identical full serialized tool request
within a single input only. Verify the first and last inputs uncached.
Carry all repeated checkpoints by exact identity.

## Real query endpoint

Report any confirmed Exact in top five over all 480 customer queries
and separately over the 379 with at least one confirmed Exact. Count
Exact or Partial as secondary. Collapse duplicate annotations and discard
14 conflicting pairs. Unknown pairs give no credit. Report their frequency
separately. Report top-20 candidate availability and a paired comparison
of final raw and gated leaders versus fixed. Resample query classes 10,000
times with seed 1729, averaging the five seeds within each request first.
Intervals are descriptive. No tuning or release.

## Three-item lists

WANDS contains no transaction records. For a separate, constructed workload
combine 378 real queries into 126 disjoint triples. Use ID hash order,
different classes and non-overlapping known Exact SKU sets inside each
triple. No product answers go to the agent. Compose the original strings
with commas and an English conjunction. Score distinct Exact hits for each
requested group within the single top five. Report full 3/3, at least 2/3,
0/1/2/3 distribution and fraction of lines covered. Contrast against the
same three independent lookups (up to fifteen slots). These lists measure
the cost of combining intents. They cannot establish ordered quantities,
customer satisfaction or fulfillment. No benchmark-specific edits to HEL.

Data hashes are in prepare.py. Before execution, the separate runner records
the index input, workloads, source and policy fingerprints. The evaluator
reads judgments after ranking. Task preparation used the source annotations
for eligibility, duplicate checks and grouping only.
