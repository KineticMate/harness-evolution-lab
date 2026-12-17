# P8.3: bounded evolution operators

## Decision

Recipes can opt into a small, versioned set of local operators.  They make the
search procedure easier to inspect without gaining authority over the release
decision.  The built-in `default-v1` and existing `staged-v1` preserve their
prior behaviour.  The new `playbook-v1` is the explicit opt-in to deterministic
proposal-ID ranking and the DEV playbook critic.

Inspect the exact opt-in surface with:

```bash
.venv/bin/hel recipes
.venv/bin/hel evolve --dataset search-v1 --harness <harness> --recipe playbook-v1
```

Every resolved recipe, operator configuration, critic report and normal spend
ledger are written to the run artifacts.

## Operator contract

`OperatorPlan` has four bounded controls:

| Control | Built-in values | Authority boundary |
| --- | --- | --- |
| `parent` | `incumbent-v1` | May retain the incumbent or abstain before a round. It cannot select an older or alternate harness. |
| `rank` | `source`, `predicted`, `proposal-id` | Orders proposals before materialisation. Equal predicted scores use proposal ID; source order is preserved intentionally. |
| `stop` | `standard`, `one-round` | Stops only after a fully completed round. |
| `critic` | `none`, `dev-playbook` | Writes observations from DEV evidence; never accepts, rejects or edits a candidate. |

Parent selectors are genuinely pluggable **only as trusted Python code**:
`register_parent_selector("name-vN", selector)`.  A selector gets the
incumbent and the evolution parent history, and returns `ParentDecision`.  It
may abstain.  The boundary checks reject a returned parent unless it is the
exact incumbent object.  There is deliberately no command-line module/import
hook: an experiment file cannot inject executable selector code.

`evolve` resolves a parent selector once per generation, with the full parent
history, then passes that decision into `run_round`.  Direct `run_round` users
get the same incumbent-only check.

## Critic and information boundary

`dev-playbook-v1` makes a bounded review useful without simulating a model: it
records, for at most `critic_limit` proposals, which observed DEV failure
categories are named by the proposal mechanism/hypothesis and flags proposals
that need human review.  It reads only `EvidencePack` clusters and proposal
text.  The artifact declares `evidence_scope: DEV only` and `model_calls: 0`.

It has no input from SELECTION or SEALED data, does not alter ranking or gate
outcomes, and adds no provider call.  Any future model-backed critic must be a
new trusted operator whose calls flow through the normal spend ledger before it
can be enabled; otherwise it is not an allowed extension.

## Safety and verification

- Static checks, candidate materialisation, DEV smoke, paired SELECTION
  evaluation and release gates are unchanged.
- Bad operator plans fail during recipe resolution, before an evolution or
  round directory is made.
- Parent abstention ends an evolution with an auditable stop reason and no
  round.
- Replays/resume use the normal `ExperienceScope`; recipe/operator settings
  are part of its serialized configuration, preventing accidental mixing.

The focused regression suite covers invalid selectors, abstention, deterministic
ties, bounded critic output, one-round exhaustion, invalid configuration before
artifacts, and restart/resume behaviour:

```bash
.venv/bin/pytest -q tests/test_operators.py tests/test_recipes.py
.venv/bin/mypy hel/evolution/operators.py hel/evolution/round.py hel/evolution/recipes.py
```
