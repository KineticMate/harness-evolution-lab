# Choosing an optimization goal

Choose a goal before the run. The same change can pass for quality and fail for cost. HEL still needs an independent release check and human approval to change the working harness.

## Try it offline

From a checkout with the development package installed, try a single DEV probe on the bundled search harness.

```bash
python -m hel.cli evolve --objective cost --probe-dev --dataset search-v1 --harness harnesses/search-agent
```

This uses a deterministic adapter and its heuristic proposer. A probe measures one batch of proposals and stops before evaluating SELECTION. A passing proposal is evidence that this batch can move the metric. A failed batch says nothing about untried edits. A probe never promotes a candidate.

For a reproducible tournament, start with the older search fixture. Compare the same five proposals under full and staged evaluation.

```bash
for strategy in full hybrid
do
  python -m hel.cli evolve --harness tests/fixtures/search-agent-v0.1.0 \
    --dataset search-v1 --rounds 1 --candidates 5 --compose \
    --objective quality --strategy "$strategy" --keep 2 --seed 0
done
```

In a local run on the public data, both chose the constraint filter already in the shipped harness. It scored 62/75 on SELECTION. Its combination with query expansion scored 61/75. Full evaluated 585 candidate–task pairs on DEV and hybrid evaluated 338. The difference of 247 pairs (42%) excludes the shared baseline and SELECTION. These counts describe the evaluation schedule even when cached executions are reused. One deterministic search round cannot establish savings on another workload.

## What qualifies

Defaults live in [the control policy](../control/release_gate.yaml). The proposer cannot edit them. A candidate needs a beneficial direction on DEV, then enough paired evidence on SELECTION. With the default policy, the lower end of the family-bootstrap 95% interval must exceed zero on the target measure. The new goals require at least eight families for this inference.

| Goal | Minimum improvement on SELECTION | How eligible candidates are ranked |
|---|---|---|
| `quality` (default) | +2 percentage points in strict success | Largest gain in strict success |
| `cost` | 5% lower mean execution cost | Largest percentage saving |
| `latency` | 5% lower p95 over all runs | Largest percentage decrease in p95 |
| `safety` | 1 percentage point fewer runs with a violation | Largest reduction in violation rate |
| `balanced` | At least one of the four thresholds, no deterioration on the other axes | Sum of supported gains divided by their respective thresholds |

Every goal keeps the caps on cost, latency, hard failures, critical regressions and category loss. A new unsafe signal on any task blocks selection by default. For the four alternatives to quality, the observed success rate must also hold on **every paired task**. A pass means no observed loss on this panel. It cannot prove equivalence in the population.

Search signals come from forbidden products returned in the top five. Orders uses the adapter's independent write monitor. HEL checks for an increase in the frequency of each signal per task, so replacing one violation with another counts as new harm. A missing monitor prevents selection under the four new goals. Zero baseline cost or p95 cannot support a relative saving. An increase above a zero baseline breaches the cap.

Offline cost is measured in fixture units. For model adapters cost is the recorded executor cost, and latency may be a token-based estimate. These metrics exclude the cost of finding a change. The campaign budget is separate and still covers execution and proposal calls.

## A decision check on the same pair

The following command compares the original search fixture with the harness shipped in v0.1.1. This is a retrospective check of decision rules. For a new experiment, predeclare a single goal and keep it throughout the run.

```bash
python -m hel.cli eval compare --baseline tests/fixtures/search-agent-v0.1.0 \
  --candidate harnesses/search-agent --dataset search-v1 --split selection --objective safety
```

The pair has 75 tasks across 25 families. It gains 15 tasks, loses none and ties on 60. The two positive outcomes below describe the same 15 fixes.

| Measure | Observed change | 95% interval | Clears the gate |
|---|---|---|---|
| Success | 47/75 to 62/75 | +4 to +36 pp | Yes |
| Tasks with a forbidden result | 15/75 to 0/75 | 4 to 36 pp reduction | Yes |
| Simulated mean cost | 0.37% lower | 0.08% to 0.68% lower | No |
| Simulated p95 | Unchanged | 0% to 0% | No |

The balanced rule also passes. No change has been released. Separately, [the controlled tests](../tests/test_optimization_goals.py) inject a 55% cost reduction at identical success to exercise an economic win. That number is synthetic.

## Search and evidence

- `--compose` reserves at least half the candidate budget for single changes when available. It tries bounded pairs of disjoint file edits, respecting the manifest. Earlier adverse DEV results for the same parent can rule out a combination. Predictions describe success only.
- `--strategy hybrid` screens deterministic candidates on nested DEV samples ordered by family. Its shortlists use the selected goal. Only full DEV and paired SELECTION can produce a winner. Use `full` to avoid pruning. The older `predicted` and `staged` screens are quality-only.
- `--resume` imports compatible DEV history. Changing the goal, screening, composition, dataset, proposer or parent prevents reuse of incompatible evidence. A probe and a tournament have separate memory scopes.
- `preflight.json` records observed headroom. `repeat_evidence.json` includes every DEV repetition. `reachability.json` lists measured edits, their gains and constraints. `screening.json` accounts for candidate–task pairs. `decision.json` and `report.md` explain selection. The round configuration includes the policy used.
- Release checks in the same lab recover recorded goals for that candidate and dataset from the local registry. All recorded economic and safety goals must still pass on the aggregate holdout. Preserve the registry alongside the snapshots. A manually imported snapshot without registry history uses the local control policy.

The Python SDK accepts `evolve(agent, dev, selection, objective="cost", compose=True)`. The MCP tools `compare` and `evolve` accept the same five goal names. MCP evolution remains restricted to deterministic adapters.
