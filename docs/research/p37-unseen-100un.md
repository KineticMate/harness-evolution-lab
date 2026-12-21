# P37.3 — Unseen WDC `100un` Product Identity Matching (Five-Arm Study)

- **Issue:** `#155` (`P37.3`, parent `#152`)
- **Runner:** [benchmark_p37_unseen.py](../../scripts/benchmark_p37_unseen.py)
- **Frozen summary:** [summary.json](p37-unseen/summary.json)
- **Archive:** `80pair.zip` (SHA-256 `b2044939cee5ea6f12148a2f3551508de3cb77660dfc91767c44daaf9d8a9c4a`)
- **Train split (threshold calibration only):** `wdcproducts80cc20rnd000un_train_large.json.gz`
- **Unseen test split (evaluated once):** `wdcproducts80cc20rnd100un_gs.json.gz`
- **Train / unseen `cluster_id` overlap:** `0` (verified programmatically before scoring)
- **Total measured live API spend:** `\$0.182914` (hard cap `\$4.00`)

## 1. Multi-Product Dependence Audit

The full `100un` test file contains `4,500` offer pairs (`500` positives, `4,000` negatives).
Graph connectivity analysis over offer IDs (`id_left`, `id_right`) reveals:

- **Connected components on full `100un`:** `1` (every pair sits inside a single connected graph of shared offers/products).
- Consequently, pair-level confidence intervals computed over all `4,500` rows would violate statistical independence.

To obtain valid paired uncertainty while preserving transparency on the full split:

1. Deterministic arms are reported descriptively on **all 4,500 rows** (thresholds calibrated strictly on `train_large`).
2. All **five arms** are evaluated once on a deterministic, hash-ordered, **strictly cluster-disjoint slice** of **160 independent pairs** (`80` positives, `80` negatives including `61` hard negatives) where **no `cluster_id` appears more than once** (`max_pairs_per_cluster_in_slice = 1`).

## 2. Full `100un` Descriptive Metrics (4,500 Rows, Deterministic Arms)

Thresholds were tuned strictly on `train_large` (`title_trigram = 0.10`, `numeric_veto_tuned = 0.10`):

| Arm | n | TP | FP (False Joins) | FN (Missed) | Precision | Recall | F1 | False-Join Rate | Cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `det_title_trigram` | 4,500 | 482 | 2,039 | 18 | 19.12% | 96.40% | 0.3191 | 80.88% | \$0.00 |
| `det_numeric_veto_tuned` | 4,500 | 402 | 1,317 | 98 | 23.39% | 80.40% | 0.3623 | 76.61% | \$0.00 |

Adding brand/model-code/numeric conflict penalties eliminates `722` false joins for free, but deterministic lexical thresholds remain unusable for automated catalog merging (`76.61%` false-join rate).

## 3. Five-Arm Comparison on Independent Cluster-Disjoint Slice (160 Pairs)

| Arm | Accuracy | TP | FP (False Joins) | FN (Missed) | Precision | Recall | F1 | False-Join Rate | Coverage / Review | Cost (USD) | USD / Correct Link |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Arm 1:** `det_title_trigram` | 70.63% | 77 | 44 | 3 | 63.64% | 96.25% | 0.7662 | 36.36% | 100% / 0 | \$0.0000 | \$0.000000 |
| **Arm 2:** `det_numeric_veto_tuned` | 71.25% | 66 | 32 | 14 | 67.35% | 82.50% | 0.7416 | 32.65% | 100% / 0 | \$0.0000 | \$0.000000 |
| **Arm 3:** `gpt-4o-mini` (raw projected text) | 73.75% | 38 | **0** | 42 | **100.00%** | 47.50% | 0.6441 | **0.00%** | 100% / 0 | \$0.0044 | \$0.000117 |
| **Arm 4:** `gpt-4o-mini` + HEL evidence & conflict veto | 77.50% | 44 | **0** | 36 | **100.00%** | 55.00% | 0.7097 | **0.00%** | 100% / 0 | \$0.0074 | \$0.000168 |
| **Arm 5:** `claude-haiku-4-5` + HEL evidence & conflict veto | **81.25%** | 51 | 1 | 29 | 98.08% | 63.75% | **0.7727** | 1.92% | 100% / 0 | \$0.1711 | \$0.003354 |

## 4. Paired Statistical Inference (160 Independent Clusters)

| Comparison | Paired Bootstrap 95% CI (pp) | Fixes / Regressions | Exact Two-Sided McNemar p | Verdict |
|---|---:|---:|---:|---|
| Arm 4 (`gpt-4o-mini` HEL) vs Arm 2 (`det_numeric_veto_tuned`) | `[-3.12, +15.62]` | `34 / 24` | `0.2370` | Directional accuracy gain, **massive FP reduction (`32 -> 0`)**, CI crosses 0 |
| Arm 4 (`gpt-4o-mini` HEL) vs Arm 3 (`gpt-4o-mini` raw) | `[-1.88, +9.38]` | `14 / 8` | `0.2863` | Directional recall gain (`+7.5pp` at `0` FP), not significant at `n=160` |
| **Arm 5 (`claude-haiku-4-5` HEL) vs Arm 2 (`det_numeric_veto_tuned`)** | **`[+1.25, +18.75]`** | **`34 / 18`** | **`0.0365`** | **Statistically significant improvement** (`+10.0pp` accuracy, `32 -> 1` FP) |
| Arm 5 (`claude-haiku-4-5` HEL) vs Arm 4 (`gpt-4o-mini` HEL) | `[-1.25, +9.38]` | `12 / 6` | `0.2379` | Directional cross-model gain (`+3.75pp`), 20× higher cost per link |

## 5. Honest Interpretation & Boundaries

- **What clearly won:** Replacing lexical baselines with LLM matching + structured evidence cut false joins from **32–44 down to 0–1** on unseen product pairs (`false_join_rate` `32.65% -> 0.00–1.92%`). `claude-haiku-4-5` + HEL evidence achieved the highest accuracy (`81.25%`), highest F1 (`0.7727`), and a statistically significant paired gain over the tuned deterministic baseline (`p = 0.0365`, 95% CI `[+1.25, +18.75]` pp).
- **What did NOT achieve statistical significance:** Adding HEL extracted evidence to `gpt-4o-mini` improved recall by `+7.5pp` (`38 -> 44` true links) while keeping `0` false joins (`F1 0.6441 -> 0.7097`), but on `n=160` independent pairs the overall accuracy delta (`+3.75pp`, `p = 0.286`) crosses zero and should be reported as directional, not proven.
- **Cost-efficiency finding:** `claude-haiku-4-5` emitted verbose prose around JSON (`23,767` output tokens vs `960` for `gpt-4o-mini`), costing `\$0.003354` per correct link vs `\$0.000168` for `gpt-4o-mini` (`~20×` cost difference). Enforcing a strict structured-output schema (`output_type`) would substantially reduce Haiku's token spend in production.
- **Explicit non-claims:** WDC `100un` measures offline product-identity matching accuracy and cost on public catalog pairs only. No retail revenue, margin, or pricing impact is claimed or inferred from these numbers.
