# Gear and HEL · 2026-12-16

Recommendation: add interchangeable search policies inside HEL. Keep evaluation, selection,
release approval and rollback under independent HEL control. Keep the first experiment
declarative. Training and executable tool edits expand the scope considerably.

Compared the HEL working copy at 5886af5 (including local edits) with
[Gear 8759626](https://github.com/rsi-gear/gear/tree/8759626a91fbaf8955696489fff9e57427032d6a).
Gear separates [search policies](https://github.com/rsi-gear/gear/tree/8759626/python/gear/search)
from [algorithm recipes](https://github.com/rsi-gear/gear/tree/8759626/python/gear/algorithms).
Its GEPA constructor uses local, bridge and global stages. Global covers the seed set.
Reserve HEL SELECTION and SEALED for their own roles outside that process.

## Direct offline runs

Fresh stores, pinned v0.1.0 fixtures, deterministic search-v1 and orders-v1, up to 4
and 6 rounds respectively. No live models. Results are cumulative SELECTION scores.

| Policy | Search, start 62.7% | Orders, start 57.1% | Candidate DEV task evaluations |
|---|---:|---:|---:|
| Default demo | 82.7% | 85.7% | 2313 |
| First two via --candidates 2 | 82.7% | 71.4% | 888 |
| Two highest predicted gains | 82.7% | 85.7% | 1098 |

Ranked and full produced identical final hashes (c06a580c1c3f and 1c13d2d579be).
Orders enumerates refund_after_cancel fourth in round one, despite its second-highest
prediction. First-two ends at 293a74f4745b. The demo's search sealed check measured
57.4% to 77.0% on 61 synthetic tasks, 95% interval for change +4.84 to +39.34 pp.
No independent orders confirmation. These results concern fixed hand-built proposals.
The ranked experiment was exploratory, chosen after inspecting the demo.

## Screening replay

[replay.py](replay.py) uses Gear's actual GEPASampler with default ratios, one common
sample per stage, our weighted paired success delta, hash tie-break and nested samples.
Widths specify survivors after local and bridge. Only DEV outcomes feed sampling and
ranking. Saved HEL decisions supply the retrospective labels. This isolates sampling
and pruning. It does not execute Gear's complete algorithm, Meta agent or Hitch.

| Survivors | Mean candidate DEV cells | Original winner retained | Any eligible retained |
|---|---:|---:|---:|
| Full | 2313 | 300/300 | 300/300 |
| 2 → 1 | 972 | 191/300 | 253/300 |
| 3 → 2 | 1429 | 252/300 | 300/300 |
| 4 → 3 | 1862 | 299/300 | 300/300 |

Cells count candidate-task pairs across five fixed rounds assuming reuse within each
round. Excludes baselines, proposal generation, SELECTION, holdout and overhead.
This measures neither dollars nor elapsed time. Only three rounds had a winner.
100 sampling seeds on those same rounds do not yield 300 independent experiments.
A different winner can change subsequent proposals. Replay cannot predict that path.

## Reproduce in a disposable copy

Use the HEL development environment and run from the copy root. Provide a clean
Gear checkout at the pinned revision through GEAR. Keep stores separate. Search
round rnd_2f3e3b5861c1 contained both five and two verdicts in different stores.
The round ID omits count and the evolution ID omits strategy and intermediate rounds.

```bash
D=$(mktemp -d)
export HEL_SEALED_DIR="$D/sealed" HEL_ARTIFACTS="$D/full"
HEL=.venv/bin/hel bash scripts/demo.sh
PYTHONPATH="$GEAR/python" uv run --no-project --with psutil --with tomli-w --with pyyaml \
  python docs/research/gear/replay.py "$D/full"
for mode in limited ranked; do
  HEL_ARTIFACTS="$D/$mode" .venv/bin/python - "$mode" <<'PY'
import sys
from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.cli import main

if sys.argv[1] == "ranked":
    original = HeuristicOrdersProposer.propose
    def ranked(self, context, count):
        return sorted(original(self, context, 5),
                      key=lambda p: (-p.predicted_effect.expected_delta_pp, p.proposal_id))[:count]
    HeuristicOrdersProposer.propose = ranked  # process-local, search already sorts

for agent, rounds in [('orders', 6), ('search', 4)]:
    result = main(['evolve', '--candidates', '2', '--rounds', str(rounds),
                   '--dataset', agent+'-v1', '--harness', 'tests/fixtures/'+agent+'-agent-v0.1.0'])
    if result:
        raise SystemExit(result)
PY
done
```

## Next experiment

1. Give each run an immutable configuration digest and separate attempt ID. Include
   strategy, widths, seed, budget, gate, proposer version and dataset checksums.
2. Add a DEV-only screening interface between validated candidates and full DEV.
   Retain full evaluation as default. Compare predicted, random and staged policies
   at matched budgets. Record discarded candidates in audit mode.
3. Freeze policies before new task families. Measure missed eligible changes,
   critical regressions, total API-equivalent spend including proposals and repeats,
   and final quality. Run noise checks before any stochastic comparison. Keep full
   HEL gates and human review. Keep screening opt-in until independently validated.
