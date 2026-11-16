# Harness Evolution Lab

**Agent Harness CI/CD.** Measure an agent, replay its failures, generate constrained
harness changes, test them as paired experiments, and promote only what survives an
independent holdout and a human review.

> Observe → Replay → Evaluate → Diagnose → Propose → Compare → Promote

The model's weights never change. What changes is the *harness*: the prompts, routing,
rewriting, retry and context policies around the model. Every change is a falsifiable
hypothesis with a prediction written down before it is tested.

Status: working vertical slice (roadmap phases P0–P2 and the core of P4) on one
agent, `search-agent`. See [what is not built](#what-is-not-built-yet).

## Quickstart

Requires Python 3.11+. No network access, API key, database or container is needed.

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```bash
HEL=.venv/bin/hel scripts/demo.sh
```

The demo builds the benchmark, records a failing run, replays it from its tool
cassette, runs the evolution loop, checks the winner on the sealed holdout and writes
a reviewable PR body. It takes a few seconds. The sealed split is written to
`~/.hel/sealed` unless `HEL_SEALED_DIR` is set.

```bash
.venv/bin/pytest -q
```

## What one run of the loop produced

These are real outputs of `scripts/demo.sh` on the bundled synthetic benchmark
(`search-v1`: 110 products, 253 tasks in 84 families). They are fully reproducible:
the executor is deterministic and all IDs are content hashes.

Baseline `07d47179808f` scores 0.581 strict success on DEV (117 tasks). The failure
analyzer clusters the 49 failures:

| Failure | Count | Linked harness file |
|---|---:|---|
| `constraint_lost` | 27 | `policies/constraints.yaml` |
| `vocabulary_gap` | 8 | `policies/query-rewrite.yaml` |
| `retrieval_miss` | 7 | `policies/query-rewrite.yaml`, `policies/fallback.yaml` |
| `ranking_miss` | 4 | `policies/retrieval.yaml`, `policies/tool-routing.yaml` |
| `no_results` | 2 | `policies/query-rewrite.yaml` |
| `category_collapse` | 1 | `policies/tool-routing.yaml` |

The proposer emits five mechanistically different candidates. Round 1:

| Candidate | Predicted | DEV | SELECTION | 95% CI | Verdict |
|---|---:|---:|---:|---|---|
| constraint-filter | +18.5 pp | +22.2 pp | **+20.0 pp** | [+4.0, +36.0] | **winner** |
| mined-expansions | +7.3 pp | +7.7 pp | −1.3 pp | [−4.0, +0.0] | rejected on SELECTION |
| broad-default-routing | +3.4 pp | −4.3 pp | – | – | rejected at DEV smoke |
| generic-cue-routing | +2.7 pp | +0.0 pp | – | – | rejected at DEV smoke |
| description-weight | +1.7 pp | +1.7 pp | +0.0 pp | [+0.0, +0.0] | rejected on SELECTION |

Round 2 re-proposes against the new champion and ends in `NO_CHANGE`.

Sealed holdout for the winner (61 tasks, 20 families, run once, aggregates only):
**0.574 → 0.770, +19.7 pp, 95% CI [+4.8, +39.3]**, cost 1.00×, no critical
regressions.

Three things worth noticing:

- **`mined-expansions` looked good where it was tuned and failed where it was not.**
  It learned synonyms from DEV wording; task families never span splits, so SELECTION
  exposed it as overfitting. Without the split it would have shipped.
- **`NO_CHANGE` is a normal outcome.** With an earlier, smaller benchmark (12
  SELECTION families) the same winning candidate had a CI touching zero and the
  system refused to select it. The fix was more data, not a looser gate.
- **The intervals are wide.** Twenty to twenty-five families support "this helps",
  not "this helps by 20 points". The reports say so.

The demo and the tests start from the pinned baseline in
`tests/fixtures/search-agent-v0.1.0`. The live champion in `harnesses/search-agent`
already contains the winning change: it was promoted through
`hel release approve` after the sealed check above.

Caveats: the benchmark is synthetic, cost and latency are simulated by the fixture
tools, and the bundled proposer is rule-based. These numbers demonstrate the
machinery, not the quality of any real agent.

## LLM proposer (optional)

`hel evolve --proposer llm` replaces the rule-based proposer with one call to
`claude-opus-5-5` per round. It gets the same DEV Evidence Pack and mutable files and
its answers go through the same patcher, gates and holdout.

```bash
.venv/bin/pip install -e '.[llm]'
```

```bash
set -a; . ./.env; set +a; .venv/bin/hel evolve --proposer llm --harness tests/fixtures/search-agent-v0.1.0
```

Credentials come from the environment (`ANTHROPIC_API_KEY`, for example from a
git-ignored `.env`). One live run on 2026-11-15, from the same baseline:

| Round | Candidate (model's own label, shortened) | Predicted | DEV | SELECTION | 95% CI | Verdict |
|---:|---|---:|---:|---:|---|---|
| 1 | negative-constraint filter | +15.0 pp | +22.2 pp | +20.0 pp | [+4.0, +36.0] | winner |
| 1 | synonym and intent expansions | +7.0 pp | +13.7 pp | +1.3 pp | [+0.0, +4.0] | rejected |
| 1 | generic-cue routing | +3.0 pp | +0.0 pp | – | – | rejected at DEV smoke |
| 1 | field weights and wider pool | +1.5 pp | +1.7 pp | +0.0 pp | [+0.0, +0.0] | rejected |
| 2 | synonym and intent expansions | +8.0 pp | +16.2 pp | +5.3 pp | [+0.0, +14.7] | needs more evidence |
| 2 | generic-cue routing | +2.5 pp | +0.0 pp | – | – | rejected at DEV smoke |
| 2 | field weights and wider pool | +1.5 pp | +1.7 pp | +0.0 pp | [+0.0, +0.0] | rejected |

The end state equals the rule-based run: one change selected, +20.0 pp on SELECTION.
The model's synonym table transferred better than the mined one (+5.3 pp against
−1.3 pp) but the interval still includes zero, so the system did not select it. This
is a single non-deterministic run; a rerun can propose something else.

## How it works

```
task ─▶ AgentAdapter ─▶ ToolGateway ─▶ fixture tools
            │                │
            ▼                ▼
        TraceRecorder    tool cassette ──▶ ReplayCapsule
            │
            ▼
   scorer ─▶ failure taxonomy ─▶ Evidence Pack (DEV only)
                                      │
                                      ▼
                            Proposer (pure data in, data out)
                                      │
                    static gate ─▶ DEV smoke ─▶ paired SELECTION
                                      │
                         constraints ─▶ evidence ─▶ WINNER | NO_CHANGE
                                      │
                 sealed holdout (separate process) ─▶ PR body ─▶ human approve
```

| Plane | Code | Rule it enforces |
|---|---|---|
| Execution | `hel/adapters`, `hel/replay/gateway.py` | The agent sees `TaskInput` only, never gold labels. Write tools are denied; budgets are enforced at the gateway. |
| Observation | `hel/observability`, `hel/replay` | Every run leaves a span tree, a tool cassette and a capsule. Payloads are redacted before storage. |
| Evaluation | `hel/evaluation` | Paired runs on identical tasks and fixture checksums. Uncertainty by cluster bootstrap over task families. |
| Evolution | `hel/evolution` | A proposal is file contents for allowlisted paths. It is built in an isolated directory and re-verified. |
| Control | `hel/control`, `control/release_gate.yaml` | Gates live outside every harness. The sealed split loads only in the release runner process and has a query budget. |

A harness is a directory ([`harnesses/search-agent`](harnesses/search-agent)); its
identity is the SHA-256 of its files. The manifest lists the only files a proposer
may change and caps patch size.

## CLI

| Command | Purpose |
|---|---|
| `hel dataset build` | Generate the benchmark; sealed split goes to `HEL_SEALED_DIR` |
| `hel harness validate [path]` | Schema-check a harness and print its SHA |
| `hel run --task ID` | Run one task; prints run, trace and capsule IDs and the score |
| `hel runs inspect RUN` / `hel runs diff A B` | Span tree; side-by-side of two runs |
| `hel replay event RUN` | Replay from the cassette; asserts zero live tool calls |
| `hel replay rerun RUN --harness REF` | Rerun on the same fixture snapshot under another harness |
| `hel eval smoke` / `hel eval run --split dev` | Evaluate a harness |
| `hel eval compare --candidate REF` | Paired A/B with CI and a gate decision |
| `hel evolve --rounds N` | Diagnose, propose, gate, select; writes round reports |
| `hel release check --candidate REF` | Sealed holdout in a trusted subprocess; writes `PR_BODY.md` |
| `hel release approve ID --reviewer NAME` | Apply the reviewed candidate to the working tree |
| `hel release rollback ID` | Restore the previous champion |
| `hel registry` | Audit log of harness status transitions |

`REF` is a harness directory or a SHA prefix of a snapshot under `artifacts/harnesses/`.

Artifacts land in `artifacts/` (git-ignored): `runs/`, `harnesses/`, `candidates/`,
`experiments/`, `rounds/`, `evolution/`, `releases/`, `registry.jsonl`.

## Guarantees that are tested

`tests/` covers the platform acceptance list from the specification:

- Replay from a cassette makes no live tool call and reproduces output and trace.
- A patch touching anything outside `allowed_mutations` (manifest, gate, scorer,
  `../` paths, new files) is rejected before any test runs.
- A hostile proposer ends the round in `NO_CHANGE` and leaves the gate file untouched.
- The sealed split cannot be loaded outside the release runner; its task IDs, queries
  and traces never appear in shared artifacts; the query budget is enforced.
- Deliberately broken harnesses are rejected by the gate.
- A candidate that overfits DEV is rejected on SELECTION.
- A failed holdout cannot be approved; approval needs a named reviewer; rollback
  restores the previous SHA.
- Over-budget runs are recorded as `budget_exceeded`, not crashes.
- Reports state `n_tasks`, `n_families`, runs per task and the CI method.

## Where this departs from the specification

The specification ([`Harness_Evolution_Lab_MASTER_SPEC.md`](Harness_Evolution_Lab_MASTER_SPEC.md),
in Polish) is the product brief. The decisions below are recorded in
[`docs/adr`](docs/adr).

- **Local content-addressed files instead of PostgreSQL, MinIO, Langfuse and FastAPI.**
  Nothing in P0–P2 needs a server. JSON/JSONL under `artifacts/` is auditable and
  diffable. ([ADR-0001](docs/adr/0001-local-artifact-store.md))
- **A deterministic executor first.** The search agent is a policy-driven BM25
  pipeline with no LLM call, so paired comparisons are exact and free.
  ([ADR-0002](docs/adr/0002-deterministic-search-agent.md))
- **Proposals are data, not code or diffs.** A proposal carries full new contents of
  allowlisted declarative files; the diff is derived for audit. This removes the
  need for a container sandbox while the editable surface is YAML.
  ([ADR-0003](docs/adr/0003-declarative-proposals.md))
- **Strict success with a family-level bootstrap** as the headline metric, and a
  selection rule that requires the CI lower bound above zero.
  ([ADR-0004](docs/adr/0004-selection-statistics.md))
- **Sealed holdout as a separate process with a ledger**, not a separate service.
  ([ADR-0005](docs/adr/0005-sealed-holdout.md))

## What is not built yet

- **LLM-backed agent.** The executor is still deterministic, so an LLM proposer can
  only turn the knobs the five policy files expose. Repeats per task and variance
  handling only matter once the executor is stochastic.
- **`checkpoint_fork` replay** and the **stateful digital twin** (P3).
- **Canary, shadow traffic and automatic rollback triggers** (rest of P4). `approve`
  and `rollback` are manual and act on the working tree only.
- **Second adapter, Harbor integration, dashboard** (P5).
- **OS-level isolation.** The sealed split is protected by process separation and a
  separate directory, not by IAM. The bundled demo holdout is regenerable from a
  public seed, so it is not secret; a real deployment supplies its own.
- **OpenTelemetry export.** Spans follow the contract in the specification but are
  written as JSONL only.

## Repository layout

```
hel/                 core, observability, replay, evaluation, evolution, control, cli
hel/adapters/search  the search agent, its diagnostics, proposer and benchmark generator
harnesses/           versioned harnesses (the editable surface)
control/             release gate policy (immutable to proposers)
datasets/search-v1   catalog, DEV and SELECTION splits with checksums
tests/               unit, end-to-end and security tests
docs/adr/            architecture decision records
scripts/demo.sh      the full loop in one command
```
