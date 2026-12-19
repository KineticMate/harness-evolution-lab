# Product Search · guarded exclusions and retrieval

**Hold deployment.** The combined policy passed 42/60 new requests compared
with 26/60 for the installed filter. It fixed 17 cases and broke one. Two
requests lost a previously covered product group, including one that had
already failed. The gain of 26.7 percentage points has a 95% paired family
bootstrap interval of 13.3 to 40.0 points. It failed the coverage gate.

The [frozen method](method.md) uses 60 [new requests](queries.json) in 30
two-phrasing families on the existing synthetic catalog. Query authors
worked independently of policy development. No release split or paid model
was used. The mix differs from P5. All comparisons below use the same new
requests. The [implementation notes](implementation.md) explain the two
repairs and the separate replay on 237 known tasks.

## What transferred

| Frozen comparison | Successes / 60 | Fixed | Broken | Previously covered groups lost |
|---|---:|---:|---:|---:|
| Previous P5 policy → add protection only | 38 → 38 | 0 | 0 | 0 |
| Previous P5 policy → newly learned guarded filter | 38 → 42 | 4 | 0 | 1 |
| Installed filter → newly learned guarded filter | 26 → 42 | 16 | 0 | 1 |
| Installed filter → new retrieval only | 26 → 26 | 1 | 1 | 1 |
| Newly learned guarded filter → add retrieval | 42 → 42 | 1 | 1 | 1 |
| Guarded filter with legacy vocabulary → combined | 42 → 42 | 1 | 1 | 1 |
| Installed filter → combined | 26 → 42 | 17 | 1 | 2 |

The protection switch restored all seven previously lost groups on known
tasks. On new requests the switch by itself changed no rankings. Relearning
the filter boundaries added four passes over P5. On one courier-bag request
the cue *omit* caused the filter to remove the requested 450x550 bag along
with the unwanted 350x450 bag. The protected match was the wrong size.
The number of fresh queries returning a prohibited product fell from
23 to 6. One list was already empty and no new list became empty.

The [pre-ranking pools](pools.json) contained 73/84 required groups with the
guarded filter and 74/84 with the new rewrite. Six pools and five final lists
changed. The strict success difference was zero with a 95% interval from
−5 to +5 points. There is no net retrieval gain in task success.

- A request for an erasable writing tool gained two pencils. The rewrite
  added *pen* and *pencil*. The old pool missed the required group.
- An artwork dispatch request lost the orientation stickers from its top
  five. Expanding *mail* to *poly*, *mailer* and *bag* placed three courier
  bags high in the list. The request fell from two covered groups to one.

The [trace replays](trace-changes.json) use the frozen policies. These are
post-lock diagnostics. No edit was selected using these requests.

## Four variants across five seeds

Mean passes out of 60. The final column counts actual DEV attempts across
all five trials. Repeated tasks are paired across seeds.

| Policy | G0 | G1 | G2 | G3 | G4 | G5 | DEV attempts |
|---|---:|---:|---:|---:|---:|---:|---:|
| Fixed | 26 | 26 | 26 | 26 | 26 | 26 | 3,555 |
| HEL Hybrid | 26 | 42 | 42 | 42 | 42 | 41.6 | 11,235 |
| HEL Adaptive | 26 | 42 | 42 | 42 | 41.6 | 41.6 | 9,526 |
| GEAR GEPA | 26 | 42 | 42 | 42 | 42 | 41.0 | 10,819 |

G0 starts before the repository filter. Fixed applies that filter and
the legacy vocabulary in G1 and G2, then holds. Each optimizer had access
to the same learned edits in reserved proposal slots. All 15 trials selected
the guarded filter in G1 and the new retrieval policy in G2. GEPA used the
pinned upstream search loop with a local planner. HEL created the two edits.
Three Adaptive trials held the last leader in G5 after stopping at G4.

Hybrid and Adaptive each finished at 41–42 passes per seed. GEPA finished
at 39–42. Adaptive's difference from GEPA was +1.0 percentage point with
a 95% interval from −1.3 to +3.7 points. The sample does not establish
superiority. Adaptive spent 1,293 fewer DEV attempts than GEPA and 1,709
fewer than Hybrid. The shared discovery cost is separate.

### DEV leaders

Mean passes out of 237 show further gains after G2 confined to development.

| Policy | G0 | G1 | G2 | G3 | G4 | G5 |
|---|---:|---:|---:|---:|---:|---:|
| Fixed | 136 | 167 | 176 | 176 | 176 | 176 |
| HEL Hybrid | 136 | 208 | 219 | 219 | 219.4 | 220.2 |
| HEL Adaptive | 136 | 208 | 219 | 219.8 | 220.8 | 220.8 |
| GEAR GEPA | 136 | 208 | 219 | 219 | 219 | 221 |

The [transition audit](transitions.json) preserves actual controller choices.
Relative to historical G0 even the installed filter loses one DEV group.
Compared to the installed filter, the verified G1 and G2 repairs lose no
DEV groups. After G2 there are 14 optimizer transitions with a regression
on DEV under the coverage and safety rules. They remain visible as research
results and cannot justify promotion. The default harness is unchanged.

## Audit and reproduction

[Per-seed results](results.csv) · [locked leaders](locked.json) ·
[trial receipts](trials.json) · [summary](summary.json) ·
[regradable rankings](unique-grades.json) · [protocol](protocol.json)

The study counted 25,122 discovery and verification attempts, 35,135
optimization attempts, 7,200 checkpoint validations and 420 direct
validations. **67,877 offline executions, USD 0 in model API fees.**
Development probes, tests and audits are separate. A seven-control DEV
replay costs 1,659 local executions each time. The diagnostic replay uses
six. The archive deduplicates identical rankings by harness SHA after
measurement. Regrading can check scores from IDs but cannot authenticate
the chronology of an experiment.

Run from this revision with development dependencies installed.

```sh
python docs/research/product-retrieval/check.py --replay-dev
python docs/research/product-retrieval/trace_changes.py
```

For a new offline run use macOS, new output directories and a local
GEAR checkout at `8759626a91fbaf8955696489fff9e57427032d6a`.
The historical P5 checker requires the original source at `bddfb50`.

```sh
python -m scripts.transfer_discover --out artifacts/discovery
python -m scripts.run_transfer --proof artifacts/discovery --gear "$GEAR_ROOT" \
  --out artifacts/comparison \
  --pin a07b3c0f053ab66ba9063fcb238a43ef7614036616053a820f293ed665967b5e
python -m scripts.run_transfer --proof artifacts/discovery --audit artifacts/comparison
```
