# Product Search · transfer of a learned filter

## Scope and order

The old 60-query challenge is public and joins the 117 DEV tasks. All policy
development, including rejected designs, used those 177 tasks. A separate
author and reviewer prepared 60 new requests in 30 two-query families using
the same synthetic product catalog. They did not run candidate policies.
The pool deliberately stresses exclusions (36 requests), with 12 specific
product and 12 multi-product requests. It is a diagnostic sample, with no
estimate of production prevalence. No model API, selection or sealed split.

## P2–P4 · once before P5

1. Start with the repository search harness, which already filters simple
   exclusions. Measure all unique legal one-step P14b edits against it.
   Report every persistent failure and localize it using the execution trace.
   A failed one-step sweep says nothing about multi-step reachability.
2. Trigger the only implemented synthesis grammar when a constraint stage
   still returns forbidden products under every edit in at least two families.
   Infer short literal boundaries from DEV violations only, with support from
   two families, at least one persistent anchor and a clean-control veto.
   Require independent first-position support. Avoid catalog terms.
3. Enumerate pre-search and post-ranking interventions, widths 1/2/4/8 and
   shared-word protection on/off. The latter preserves words shared with
   the positive request and, in results mode, words present in every result
   when at least two are returned. Post-ranking removal does not refill slots.
   The rule language and this safeguard are human-designed. The detector
   chooses the target, cues, phase and parameters using observations.
4. Require repairs of persistent errors in at least two families, no lost
   successes, no additional forbidden IDs and no extra tool calls per task.
   Rank by target repairs, total successes, fewer forbidden IDs, narrower
   scope and protection. Abstain on no eligible rule. Verify the winner
   independently in an isolated copy using parent → candidate → parent.
   Check exact file restoration and all outputs. The shared discovery limit
   is 8,000 adapter attempts, counted separately from search and validation.
   This includes the final DEV procedure only. Development probes and tests
   are outside that count. No automatic release.

## P5 · decisions before scoring

- Pin the source, verified policy, query bytes, baseline and protocol. Use
  the same four policies as the prior [study](../product-search/method.md)
  on the enlarged DEV sample. G0 uses search-agent-v0.1.0, before the
  existing filter. Five independent runs per policy on seeds 11, 29, 47, 71
  and 97. Cap each at 2,100 physical DEV attempts including G0, no shared
  execution caches. Every optimizer gets three slots per active generation.
- Fixed uses the existing constraint filter in G1 and mined expansions in
  G2, then carries its last result. For each optimizer reserve two G1 slots
  for the old and learned filters. Give the third to its first other proposal.
  Each optimizer can reject the repair. Subsequent slates follow the standard
  controllers with the learned action legal on unseen configurations.
  This tests shared access to a HEL-discovered edit. GEPA does not synthesize it.
- Current HEL uses hybrid screening and one finalist. Adaptive HEL interleaves
  errors and controls, allows 18 extra tie probes per round, and can abstain
  or stop on low progress. Sample sizes are 35, 88, 177. HEL promotes only
  strict gains on completed DEV blocks. GEAR runs upstream GEPA 8759626 with
  the local planner, shared G1 policy and its own promotion logic. Controllers
  run in macOS sandboxes without network, repository access or writes.
- Lock all 120 leaders before parsing the fresh requests for evaluation.
  Reject overlap with known IDs, family IDs, normalized texts or complete
  relevance/exclusion signatures, including the public P14b challenge.
  Evaluate all checkpoints plus two precommitted direct controls. Charge
  7,200 + 120 validation runs. Recompute grades from the returned product IDs.
- The primary comparison isolates the direct edit against its actual P4
  parent. Require a positive lower bound of the paired family bootstrap 95%
  interval, no lost successes and no new forbidden IDs on any query.
  Report list lengths too. A positive point estimate alone is insufficient.
  Score using the existing top-five success threshold and zero forbidden IDs.
- Secondary comparisons use G5 against fixed and GEPA, with identical tasks
  and seed pairing. Average seeds within each task before resampling the 30
  families 10,000 times (seed 1729). Report pointwise intervals and inspect
  regressions and new forbidden IDs. No best-generation selection. An
  optimizer advantage would require positive lower bounds against both
  controls and no safety regressions. Execution counts describe observed
  effort and cannot establish equivalent quality.
