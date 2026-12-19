# Product Search · four independent policies

This is a new, offline search experiment based on db7b7d5. The primary outcome
is strict success at G5 on new query families in the existing synthetic catalog.
This measures transfer of a selected search configuration to new requests.
It does not test a different catalog, live agents or recursive improvement.

## Decisions frozen before scoring

- Use the P14.2b fixture hashes, start at search-agent-v0.1.0, use only
  search-v1 DEV (117 queries, 39 families) for training. Run seeds 11, 29,
  47, 71 and 97 in separate controllers and caches. Each planner gets the same
  action vocabulary. Mine the expansion table once from that run's G0 evidence.
  Static gates and deduplication apply before execution.
- Hard cap of 1,200 physical DEV task executions per seed and arm including G0.
  Count at SearchAdapter.run. Reuse earlier work only within the same trial
  and configuration. Charge every partial observation. A cap violation aborts
  the experiment. No backfill with other trials. The cap accommodates the
  historical GEPA maximum of 1,186 and up to 18 extra tie probes per round
  above HEL's 1,107 nominal calls. Five rounds at most, three proposals
  per active optimizer round, no providers, external API cost USD 0.
- Fixed control applies constraint-filter in G1 and mined-expansions in G2
  regardless of scores, then holds. It was chosen retrospectively from earlier
  DEV work. Charge G0, G1 and G2 in full.
- Current HEL uses the P14.2b native proposer with seeded exploration and the
  db7b7d5 quality Hybrid filter, one finalist, nested samples of 23 and 58.
- Adaptive HEL uses the evidence-ranked proposer, the same sample widths,
  interleaved errors and controls, up to 18 extra candidate-task pairs for
  cutoff ties each round and abstention on unresolved boundaries. Stop when
  the last two completed rounds gained less than one percentage point of
  DEV success in total. Record the last leader for subsequent checkpoints
  without doing further search. This is a joint intervention.
- Both HEL arms require strictly higher full DEV success to move to a new
  leader. GEAR uses pinned upstream GEPA 8759626 with its own local/bridge/global
  promotion and the existing P14.2b rule planner. Record the selected leader
  at every checkpoint, even if an earlier configuration scores better later.
  No arm gets results from another arm or from the challenge.
- Commit to query and source checksums before training. Only after all
  120 checkpoint decisions are locked, score each independently on every
  challenge query. Charge these validation calls separately. No release split,
  SELECTION or sealed access. Do not select a generation on challenge results.
- Score top five with the existing task thresholds and exclusions. Independently
  regrade from returned product IDs. Average seeds within family and weight
  families equally. Report paired gains and losses and pointwise 95% bootstrap
  intervals over families (10,000 resamples, seed 1729). Seeds repeat tasks.
  Intervals condition on those seeds and this catalog. Inspect forbidden hits.
- The primary claim requires G5 to beat both the fixed and GEPA controls,
  with the lower endpoints above zero and no new forbidden hits. Compare to
  current HEL separately. Lower cost alone cannot establish equal performance.
  No deployment or change to release gates follows from this experiment.
