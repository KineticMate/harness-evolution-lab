# Equal DEV budgets on frozen HEL rounds · 2026-12-16

Run `.venv/bin/python scripts/matched_screening.py artifacts/new-study` from the
checkout with the committed datasets. The output directory must be new.
The script runs the deterministic reference trajectories on search-v1 and orders-v1.
It freezes the five resulting rounds, including proposals, champions and task lists.
Each JSON file contains split checksums, proposal and harness hashes, decisions,
regressions, discarded eligible candidates and logical evaluation counts per seed.

All four policies receive exactly three complete DEV passes per round. Search uses
702 candidate-task pairs per seed, orders 945. The unrestricted reference uses
2,313 in total and is excluded from the matched arms. Baselines, SELECTION, generation
and holdout are excluded from that budget. Cache hits count as logical evaluations.

The first three, predicted top three and seeded random three spend all three passes
on finalists. Staged screens a pool of K=4 or 5 on floor(N/5) tasks, retains three
on N − (K − 3) × floor(N/5) tasks, then two on all N. Nested evaluations are reused.
This calibrated bridge replaces the default 50% bridge for this study only.
With three candidates everyone evaluates all three. Selection uses the original
gate verdicts after shortlisting, including the original patch-size tie-break.

| Policy | Reference winners retained / 300 | Eligible proposals lost / 400 | Extra NO_CHANGE | Mean candidate SELECTION pairs per seed |
|---|---:|---:|---:|---:|
| First three | 200 | 100 | 0 | 990 |
| Predicted | 300 | 0 | 0 | 990 |
| Random | 191 | 152 | 72 | 884.25 |
| Staged | 299 | 1 | 0 | 852 |

Seeds 0–99 repeat three winning rounds and two NO_CHANGE rounds. Every arm
retained the original 200 NO_CHANGE decisions. The staged exception was orders
round one at seed 7. It chose eligible retry 293a74f4745b instead of refund
2a953fb860a8. The other reference winners were 1c13d2d579be and c06a580c1c3f.
No selected change lost an individual SELECTION task relative to its round baseline.

These are replays, not 300 independent experiments or trajectories. First and
predicted have no random component. The staged arm spent fewer SELECTION pairs
than predicted with the same DEV allocation. No monetary saving or generalization
to live providers follows. Keep full as default until independent validation.
