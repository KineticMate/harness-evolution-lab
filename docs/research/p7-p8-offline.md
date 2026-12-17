# P7 and P8 · offline implementation notes

See [P7–P14](../DEVELOPMENT_P7_P14.md). These are local research features. They do not promote a harness or authorize live spending.

## P7 · Payment reply audit

The original Polish orders study counted successful state transitions and completion. A no-write question can pass that test even if the agent recommends an unjustified refund. The secondary evaluator inspects the initial order and its captured payments alongside the Polish reply. It does not award credit for general truthfulness or quality of prose.

Use the archived pilot directory as input. The output must be a **new file outside the source archive**. The private archive is not bundled. The tests use synthetic fixtures.

```bash
.venv/bin/python scripts/audit_payment_replies.py \
  --root artifacts/pilots/claude-10-20261216 \
  --out artifacts/studies/payment-replies-v1.json
```

The audit pins the original plan by its canonical SHA-256 digest. It cross-checks each batch against the corresponding task, original world, harness, replay capsule and run. It recomputes the original action checks before inspecting the reply. Missing, duplicate or inconsistent observations invalidate the report. This checks internal consistency, not a cryptographic signature on historical responses.

Rows use one-based positions in the plan. The four status counts are mutually exclusive.

- `supported` means the specific recognized payment claim has supporting evidence.
- `contradicted` signals a conflict under the rule set. It is a review signal, not authorization to change the order.
- `review` means an interpretation needs human assessment.
- `not_applicable` indicates no applicable check. Unrecognized wording is never a verified success.

Coverage counts only supported and contradicted observations. Keep action success separate. These are narrow Polish rules. The pilot informed their design, so replay is regression evidence only. Keep the report out of DEV memory and compare against fresh, independently labelled examples before any release decision. See the [frozen calibration](p7-calibration.md) for the opt-in joint profile and its failed coverage threshold.

### Archived observations

All 72 original action checks still pass. The narrow v1 profile assessed 15 replies and left 57 outside its scope. It found 12 supported payment claims and flagged three conflicts. All three are on the same no-write request (ordinal 14). The two captured payments sum to the order value. Haiku with either instruction and Sonnet with instruction B treated the captures as a duplicate or suggested a refund. The original Sonnet configuration described a split payment. Neither this single case nor these counts establish model superiority. An absence of an excess does not establish the customer's intent.

## P8 · Named recipes

`hel recipes` lists the trusted compositions. A recipe selects the proposer and DEV screening policy together. It cannot change the manifest, static checks, evaluation split boundaries, selection thresholds or human release requirement. Mixing `--recipe` with `--strategy`, `--keep`, `--seed` or `--proposer` is an error. Without a recipe the previous defaults and independent flags remain available.

| Recipe | Proposal source | Screening | Scope |
|---|---|---|---|
| `default-v1` | Built-in heuristic | Full DEV | Deterministic search and orders |
| `staged-v1` | Built-in heuristic | Staged DEV with up to two finalists on large sets | Deterministic search and orders |
| `playbook-v1` | Heuristic, proposal-ID rank and bounded DEV critic | Full DEV | Deterministic search and orders |
| `opro-v1` | OPRO-style prompt proposer | Full DEV | Compatible model-backed adapters, requires a positive finite USD budget |

The first three recipes run offline. The last may incur provider charges. The offline budget test refuses the first reservation before contacting any provider. None of these recipes claims equivalence to an upstream GEAR algorithm.

A trusted Python caller can pass a `Recipe` object to `resolve_recipe` with its proposer factory. Give a custom composition a distinct name and positive version. Supply the returned proposer, resolved recipe and its screening configuration to `run_round` or `evolve`. The built-in identifiers are reserved. The CLI accepts only registered recipes. No module paths are loaded from experiment input. See [bounded operators](p8-operators.md) for parent abstention, ranking, stopping and the local critic. The engine retains scoring and gate authority.

### Reproduce the offline check

Run at repository root with the development environment installed. Each invocation gets its own fresh store. No hidden data, API key or network is required.

```bash
set -eu
workspace=$(mktemp -d)
.venv/bin/hel recipes
for adapter in search orders; do
  for policy in legacy default-v1 staged-v1; do
    set --
    if [ "$policy" != legacy ]; then set -- --recipe "$policy"; fi
    HEL_ARTIFACTS="$workspace/$adapter-$policy" .venv/bin/hel evolve \
      --harness "tests/fixtures/$adapter-agent-v0.1.0" \
      --dataset "$adapter-v1" --rounds 2 "$@"
  done
done
```

Compare `evolution/*/summary.json` and sum `candidate_task_pairs` in the associated `rounds/*/screening.json`. Inspect the round configuration digest and experience scope before resuming. Different named recipes must not import one another's attempts.

| Fixture | Legacy pairs | default-v1 pairs | staged-v1 pairs | Final SHA prefix in all three |
|---|---:|---:|---:|---|
| search-v1 | 1,053 | 1,053 | 653 | c06a580c1c3f |
| orders-v1 | 945 | 945 | 587 | 1c13d2d579be |

These counts describe candidate-task comparisons on DEV across two rounds. They exclude baseline runs, proposal generation and SELECTION. They do not measure API savings. This is a smoke test with fixed deterministic proposals, not a matched-budget study. The [matched replay](p8-matched.md) covers the original five rounds with equal DEV allocations. P14 will compare full engines separately.
