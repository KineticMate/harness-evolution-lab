# P14.2c · Physical execution savings

## Protocol

Reuse [P14.2b](../p14b/method.md) at the verified implementation digest,
including the 117 DEV tasks, public 50-question challenge, shared action
vocabulary and seeds 11, 29, 47, 71 and 97. The challenge was seen in
P14.2b. This is a repeat comparison on known fixtures. No release split or
provider is accessed. No candidate can use challenge feedback.

Each trial runs five generations, three new configurations per generation,
with separate controller processes, stores and caches. A cache entry is scoped
to one trial, candidate and task. Count an execution at the call to
SearchAdapter.run. Reuse earlier outcomes of the same candidate without
running those tasks again. Count additional tasks for older candidates in
the generation requesting them. Log catalog lookups separately.

* HEL and Random Search retain the full-block controls from P14.2b.
* GEAR uses the existing upstream GEPA adapter. Requested local, bridge and
  global scopes now trigger actual evaluation of missing tasks only.
* HEL Hybrid uses HEL's parent, heuristic proposals and exploration seed.
  Draw nested family samples per task category with a separate random stream.
  Evaluate three candidates on the first third rounded up per category, two
  on the first two thirds rounded up, then one on all families. Resolve
  screening ties by candidate ID. Replace the incumbent only on strictly
  higher full DEV success.

Primary comparison is G5 challenge success and training task executions
against full HEL. The full training allocation is 117 + 5 × 3 × 117 = 1,872
per trial. Each arm has five trials, or 9,360 executions at full allocation.
Lock all 120 decisions before measuring G0 through G5 on the challenge,
charging all 6,000 validation calls separately even for repeated incumbents.
Report savings relative to four full allocations. This denominator is a
counterfactual, with two actual full controls. No claim about monetary
savings, live quality, latency or statistical equivalence follows.
