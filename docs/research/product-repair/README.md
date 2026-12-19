# Product Search · can HEL repair its own filter?

**The learned rule improved 28/60 to 39/60 on new requests. Hold deployment.**
It fixed 11 failures across ten families, with no pass lost, and removed the
wanted item on four already failing requests. The direct gain was 18.3 percentage
points, with a paired family bootstrap 95% interval of 10.0 to 28.3 points.
All 11 wins came from the 36 requests that explicitly excluded alternatives.

The comparison used a deterministic agent and a synthetic catalog. See the
[frozen method](method.md), [query design](queries.md), [new requests](queries.json)
and [graded outputs](unique-grades.json). The sample deliberately concentrates
on the failure under investigation. Its raw success rate cannot be compared
with the 45/60 on the [previous query mix](../product-search/README.md).

## What the system learned

- **P2.** On 177 known requests the existing filter passed 139. Trying
  [23 legal single edits](proof/legacy.json) left 18 errors that none fixed.
  The [trace analysis](proof/diagnosis.json) located nine retrieval misses,
  one ranking miss and eight persistent exclusion failures. Five extracted
  nothing and three extracted terms that removed nothing. This diagnosis
  characterizes the tested actions only.
- **P3.** The system inferred the markers `not`, `instead of` and `rather than`.
  It evaluated [16 edits](proof/synthesis.json). Three cleared the constraints.
  The [winner](proof/accepted.yaml) acts on the ranked list, considers up to
  four tokens following the marker, and protects shared terms. It fixed six
  of the eight target cases in six families and five additional DEV requests.
  The two target failures left concerned a plastic-free mailer and barcode
  labels. Retrieval and ranking have no synthesis grammar here.
- **P4.** In an isolated harness copy the [independent verifier](proof/verification/receipt.json)
  measured 139 → 150 → 139. No formerly successful task failed, no new
  prohibited product appeared and each run used 177 catalog lookups. The
  parent files and all output records matched after rollback. Only the YAML
  policy was mutable. No candidate code was executed.
- **Human contribution.** Engineers provided the diagnosis categories,
  bounded interpreter and tests. The initial query-only approach abstained
  on DEV. We then added a post-ranking operation, checked independent cue
  support, protected common result terms and required gains on the diagnosed
  cases. HEL chose the actual markers and rule parameters. All development
  occurred before P5 scoring. The study does not demonstrate autonomous
  invention of a new programming primitive.

## P5 · generation results

Every cell shows successes on the same 60 new requests. Each cell agrees
across all five seeds. The final column sums DEV attempts over those seeds.
Every controller had a separate execution cache.

| Strategy | G0 | G1 | G2 | G3 | G4 | G5 | DEV attempts |
|---|---:|---:|---:|---:|---:|---:|---:|
| Two fixed rules | 24 | 28 | 28 | 28 | 28 | 28 | 2,655 |
| HEL Hybrid | 24 | 39 | 39 | 39 | 39 | 39 | 8,385 |
| HEL Adaptive | 24 | 39 | 39 | 39 | 39 | 39 | 6,581 |
| GEAR GEPA | 24 | 39 | 39 | 39 | 39 | 39 | 7,827 |

G0 starts before the repository's existing filter. Its four extra successes
in fixed G1 belong to that earlier change. The two direct P5 controls tested
the already filtered parent and the admitted edit without any optimizer.
Their rankings match fixed G1 and the optimized G1 leaders respectively.
Fixed adds vocabulary expansion in G2 and holds thereafter.

All 15 optimization trials selected the learned action in G1. We reserved a
proposal slot for it and one for the original filter in every optimizer.
GEAR used its upstream GEPA loop and a local proposal planner. At G5 five
distinct configurations produced five different rankings across the three
optimizers, yet they passed the same 39 requests. The comparison establishes
no optimizer advantage. Adaptive spent 1,804 fewer DEV attempts than Hybrid
(21.5%) and 1,246 fewer than GEPA (15.9%). It reached the stop criterion
at the final generation in all five runs. Earlier stopping saved no rounds.

### What changed after G1

Mean successes on the **177 training requests** show why it helps to keep
DEV and fresh results separate.

| Strategy | G0 | G1 | G2 | G3 | G4 | G5 |
|---|---:|---:|---:|---:|---:|---:|
| Two fixed rules | 112 | 139 | 148 | 148 | 148 | 148 |
| HEL Hybrid | 112 | 150 | 159 | 160.2 | 160.2 | 160.2 |
| HEL Adaptive | 112 | 150 | 159 | 161 | 161 | 161 |
| GEAR GEPA | 112 | 150 | 159 | 160.2 | 160.8 | 161.2 |

Vocabulary expansion improved every optimizer by nine DEV passes in G2.
Later changes improved DEV again. None added a fresh pass.

## Post-lock coverage audit

The direct edit cleared the predefined success and forbidden-ID checks.
A separate [coverage audit](coverage.json) found a reason to hold the policy.

| Direct controls | Existing filter | Learned filter |
|---|---:|---:|
| Success on exclusions | 4/36 | 15/36 |
| Wanted product present on exclusions | 35/36 | 31/36 |
| Requests with a forbidden product | 31 | 16 |
| Forbidden product occurrences | 35 | 17 |
| Success on specific products | 12/12 | 12/12 |
| Multi-item success at two of three | 12/12 | 12/12 |
| Multi-item requests with all three | 10/12 | 10/12 |
| Total returned products | 299 | 250 |
| Empty lists | 0 | 2 |

For example, the request for a double-wall 150x100x80 shipping box had both
wall types in its original top five. Filtering left the desired box. For
honeycomb paper cushioning without plastic bubble wrap, the filter removed
all five products, including the correct one. Four requests lost relevant
products while remaining failures. The same check identifies three such
cases on DEV using the equivalent G1 policies. Two newly empty lists occur
in each pool. Truncating the original P5 lists to the candidate lengths
would give 29/60. This is a retrospective check using the observed lengths.

The next acceptance test should preserve every previously covered relevant
group and avoid new empty lists. Keep the 60 exposed requests for regression
testing. Use new families for the next measurement. The repository default
harness is unchanged.

## Reproduce

From this checkout with development dependencies installed, regrade saved
IDs, compare the [DEV controls](dev-controls.json) to the verifier, check the
[120 decisions](locked.json), and recompute the [summaries](summary.json)
and [per-seed CSV](results.csv).

```sh
python docs/research/product-repair/check.py
```

For a complete offline rerun, use macOS and a clean local GEAR checkout
at `8759626a91fbaf8955696489fff9e57427032d6a`. Set `GEAR_ROOT` to that path.
Use new output directories. The archived [protocol](protocol.json) pins
the study inputs and code. Run the prior study's separate source-pinned
checker from its original commit `2c00e6d`.

```sh
python -m scripts.repair_discover --out artifacts/discovery
python -m scripts.run_repair --repair artifacts/discovery --gear "$GEAR_ROOT" \
  --out artifacts/comparison \
  --pin b66f4d96cfb3ec6c52b919b0a571012e9f5923d53fa3cc416a9a3582ee698335
python -m scripts.run_repair --repair artifacts/discovery --audit artifacts/comparison
```

The measured study used 4,248 diagnosis, 2,832 synthesis, 531 verification,
25,448 optimization, 7,200 checkpoint validation and 120 direct control
attempts. Total **40,379 offline adapter executions**, excluding preliminary
development probes and unit tests. No paid API calls. The compact archive
deduplicates deterministic rankings by harness SHA after scoring. It supports
regrading and does not authenticate execution history. Full local receipts
include the actual call ledger for each trial.
