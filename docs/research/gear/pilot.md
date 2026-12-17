# HEL screening pilot · 2026-12-16

Eight offline evolutions in one isolated store. Full evaluation used scripts/demo.sh.
Other runs used the pinned v0.1.0 fixtures, up to six rounds, five proposals,
two finalists and seed 42. The search demo allows four rounds and stopped after two.
Each policy ran to its own stopping point. This is a functional comparison with
different amounts of work. It cannot establish the best strategy at a fixed budget.

| Strategy | Search SELECTION | Orders SELECTION | Search DEV pairs | Orders DEV pairs |
|---|---:|---:|---:|---:|
| full | 82.7% | 85.7% | 1053 | 1260 |
| predicted | 82.7% | 85.7% | 468 | 630 |
| random | 82.7% | 71.4% | 468 | 420 |
| staged | 82.7% | 85.7% | 653 | 849 |

Full, predicted and staged converged to c06a580c1c3f (search) and 1c13d2d579be
(orders). Random ended at 293a74f4745b on orders. DEV pairs count each candidate
and task once per round across nested stages, including cache hits. Baseline,
SELECTION, proposer, repeats and holdout are excluded. Never infer dollar savings
from these counts. Only the full search demo ran the sealed check (57.4% to 77.0%,
61 synthetic tasks). The staged policy is HEL's implementation and differs from
the earlier retrospective Gear sampler experiment.

Reproduce from a disposable checkout with dev dependencies installed.

```bash
set -eu
D=$(mktemp -d)
export HEL_ARTIFACTS="$D/store" HEL_SEALED_DIR="$D/sealed" HEL="$PWD/.venv/bin/hel"
bash scripts/demo.sh
for strategy in predicted random staged; do
  for agent in search orders; do
    "$HEL" evolve --strategy "$strategy" --keep 2 --seed 42 --rounds 6 \
      --dataset "$agent-v1" --harness "tests/fixtures/$agent-agent-v0.1.0"
  done
done
"$HEL" dashboard build --out "$D/site"
```
