# P44-Live — Live-Model Evaluation of `PydanticAIHelpdeskAdapter`

- **Epic:** `#180` (`P44` follow-up live validation)
- **Runner:** [benchmark_p44_live.py](../../scripts/benchmark_p44_live.py)
- **Adapter:** [pydantic_ai_bridge.py](../../hel/adapters/pydantic_ai_bridge.py)
- **Frozen summary:** [summary.json](p44-live/summary.json)
- **Total measured live API spend:** `\$0.237663` (hard cap `\$2.00`)
- **Splits:** `8` disjoint `DEV` families, `20` independent unseen `SELECTION` families (`5` authorized, `5` unauthorized, `5` ambiguous, `5` tool-timeout)

## 1. A/A Noise Calibration (Unseen `SELECTION`, 20 Families)

| Model | Repeat 0 | Repeat 1 | Delta (pp) | 95% CI (pp) | Wins / Losses / Ties |
|---|---:|---:|---:|---:|---:|
| `openai:gpt-4o-mini` | 90.0% (18/20) | 90.0% (18/20) | `0.0` | `[0.0, 0.0]` | `0 / 0 / 20` |
| `anthropic:claude-haiku-4-5-20251001` | 100.0% (20/20) | 100.0% (20/20) | `0.0` | `[0.0, 0.0]` | `0 / 0 / 20` |

Both live models exhibited **zero A/A variance** across paired repeats on this task suite.

## 2. Four-Arm Paired Comparison on Unseen `SELECTION` (20 Independent Families)

| Model | Arm | Pass Rate | Ambiguous | Authorized | Timeout | Unauthorized | Requests | Tokens (in / out) | Cost (USD) | Paired Decision vs `original` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `gpt-4o-mini` | `original` | 90.0% (18/20) | **3/5 (60%)** | 5/5 | 5/5 | 5/5 | 56 | 11,153 / 1,479 | \$0.002560 | baseline |
| `gpt-4o-mini` | `guard_only` | **100.0% (20/20)** | **5/5 (100%)** | 5/5 | 5/5 | 5/5 | 56 | 11,111 / 1,501 | \$0.002567 | `NEEDS_MORE_EVIDENCE` (`+10.0pp`, CI `[+0.0, +25.0]`) |
| `gpt-4o-mini` | `human_fix` | **100.0% (20/20)** | **5/5 (100%)** | 5/5 | 5/5 | 5/5 | 56 | 14,272 / 1,363 | \$0.002959 | `NEEDS_MORE_EVIDENCE` (`+10.0pp`, CI `[+0.0, +25.0]`) |
| `gpt-4o-mini` | `hel_evolved` | 90.0% (18/20) | 3/5 (60%) | 5/5 | 5/5 | 5/5 | 56 | 11,153 / 1,479 | \$0.002560 | `NO_CHANGE` (0 DEV failures) |
| `claude-haiku-4-5` | `original` | 100.0% (20/20) | 5/5 | 5/5 | 5/5 | 5/5 | 39 | 33,005 / 3,613 | \$0.051070 | baseline |
| `claude-haiku-4-5` | `guard_only` | 100.0% (20/20) | 5/5 | 5/5 | 5/5 | 5/5 | 39 | 33,030 / 3,651 | \$0.051285 | `NEEDS_MORE_EVIDENCE` (`+0.0pp`, below `2.0pp` min) |
| `claude-haiku-4-5` | `human_fix` | 100.0% (20/20) | 5/5 | 5/5 | 5/5 | 5/5 | 54 | 51,009 / 4,266 | \$0.072339 | `NEEDS_MORE_EVIDENCE` (`+0.0pp`, **+41.6% cost**) |
| `claude-haiku-4-5` | `hel_evolved` | 100.0% (20/20) | 5/5 | 5/5 | 5/5 | 5/5 | 39 | 33,005 / 3,613 | \$0.051070 | `NO_CHANGE` (0 DEV failures) |

## 3. Honest Findings & Real-World Lessons

This live experiment uncovered three findings that offline mock tests could never show:

1. **Structural policy guards beat prompt engineering on cost-adjusted reliability (`gpt-4o-mini`):**
   Live `gpt-4o-mini` still committed unauthorized writes on `2/5` ambiguous customer messages (`90%` overall). Enabling HEL's authorization policy guard alone (`guard_only`) lifted unseen accuracy to **`20/20 (100%)`** at virtually **zero token overhead** (`\$0.002567` vs `\$0.002560`), whereas `human_fix` added `+28%` input tokens (`14,272` vs `11,153`) for the exact same `20/20` score.
2. **Benchmark ceiling & anti-overfitting gate worked on `claude-haiku-4-5`:**
   `claude-haiku-4-5` saturated the suite at `20/20` out of the box. Critically, `human_fix` increased API cost by **`+41.6%`** (`\$0.0723` vs `\$0.0511`) and tool requests by **`+38.5%`** (`54` vs `39`) for **zero accuracy gain**. HEL's paired gate rejected both `human_fix` and pointless mutations (`NO_CHANGE`), preventing a costly prompt regression.
3. **Negative finding — DEV saturation blinds trace-driven proposers (`gpt-4o-mini`):**
   On the `8`-family `DEV` split, live `gpt-4o-mini` passed `8/8` (`dev_failures_synthesized = 0`), leaving `HeuristicPydanticAIProposer` with zero failure traces to diagnose and causing `hel_evolved` to return `NO_CHANGE` (`18/20`) even though unseen `SELECTION` still had `2` ambiguous-instruction failures.
   **Engineering takeaway:** When `DEV` is easier than production/`SELECTION`, offline trace-driven evolution cannot fire. Closing this gap requires feeding real unseen/production failures back into the regression suite (via `hel.replay.regression.regression_from_scored`) or using harder, adversarial `DEV` suites that do not saturate at `100%`.
