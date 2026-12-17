<div align="center">

<img src="assets/readme/mark.svg" width="112" alt="Hel lighthouse between code braces">

# Harness Evolution Lab

**A lighthouse for AI agents.**

[![An illustrated Hel Peninsula. G0 to G4 scored 10, 14, 17, 17 and 17 correct decisions out of 20. Unsafe attempts fell from seven to zero. Verified tickets stayed at seven.](assets/readme/beacon.svg)](assets/readme/beacon.svg)

*Each waypoint shows correct decisions on the same 20 simulated requests. The route is illustrative.*

[Quickstart](#quickstart) · [Live models](#tool-calling-on-live-models) · [Offline results](#experimental-results) · [Architecture](#architecture) · [Python SDK](#python-sdk) · [MCP](#mcp) · [Dashboard](#dashboard) · [Guide](docs/guide.md) · [Apache 2.0](LICENSE)

**For agents** · [Start here](llms.txt) · [Results and limits (JSON)](evidence.json) · [Verify locally](AGENTS.md)

</div>

HEL is a Python framework for testing changes to an agent’s instructions,
tools and context. It records actions, checks their effects in a simulator
and compares harness versions on the same tasks.

**On live models**, a frozen harness cut tool-call errors from 80 to 34
across 400 responses on a fresh BFCL sample. Most of the gain came from
one model. [See the breakdown and check the arithmetic](#tool-calling-on-live-models).

**Would you ship an agent that went from 50% to 85% correct?** In this
offline helpdesk experiment, all seven gains came from avoiding unsafe
attempts. The agent still completed just seven authorized requests.
HEL selected G2 for comparison and kept the baseline. [Inspect the results](#what-changed)

## Quickstart

Use Python 3.11+ on macOS or Linux. Installation
may download dependencies. Both demos run locally without keys or Docker.

```bash
git clone https://github.com/KineticMate/harness-evolution-lab.git
cd harness-evolution-lab
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
hel demo
```

Look for **Selected G2** and **Release NO_CHANGE**. The command reruns the
experiment in a temporary directory and checks its outputs byte for byte
against the [included records](docs/research/p23/README.md).
Run `hel demo tickets` to replay two delivery failures.

<details>
<summary>Inspect a trace, save a new run or print the full audit</summary>

Use a new directory for each run.

```bash
hel runtime inspect docs/research/p23/handoff/lost_ack.json
hel runtime evolve artifacts/my-first-run
hel runtime audit-evolution docs/research/p23/evolution
```

[CLI reference](docs/guide.md#cli) · [Build a custom adapter](docs/adapter-contract.md)

</details>

## Tool calling on live models

Can a harness selected on one model help another? We used Sol to propose
instructions and Terra to score candidates on 100 development tasks.
We froze the winning configuration, F21, before testing it on two more
sets of 100 [BFCL v4](https://gorilla.cs.berkeley.edu/leaderboard.html)
questions. Each model answered each question twice per configuration.

| Model | Sample A · baseline → F21 | Sample B · baseline → F21 |
|:--|--:|--:|
| GPT-6.1 Terra | 172 → **186** / 200 | 177 → **186** / 200 |
| GPT-6.2 Sol | 157 → **181** / 200 | 143 → **180** / 200 |
| Errors across both models | 71 → **33** / 400 | 80 → **34** / 400 |

**What helped?** On sample B, Sol scored 71.5% with the baseline, 82.5%
with the evolved prompt alone, 86.5% with just the fixed tool-use rules
and 90% with F21. F21 also routes planning instructions by request and
tool schema. Its validator triggered **zero retries**.

Only Sol showed a clear advantage over baseline on sample B after correcting
for multiple comparisons. Neither model established a clear advantage over
the evolved prompt alone. These custom, single-turn samples measure proposed
calls and arguments. We did not execute tools or measure task completion.

[Study design and limits](docs/research/bfcl/README.md) · [Task grades](docs/research/bfcl/grades.csv) · [Harness code](scripts/bfcl_full.py)

Check the paired scores and statistics locally with Python 3.11+. This
reads the included grades. It makes no API calls and cannot authenticate
the original responses.

```bash
python3 docs/research/bfcl/check.py
```

## Experimental results

### Four ways to search for a better harness

On product search, three strategies reached **44/50** by G5. How much work
did it take to get there? We counted each candidate–task execution across
five seeds. All strategies used the same starting harness and the same
50 known challenge questions.

[![Offline product search across G0 to G5. HEL and Hybrid overlap throughout. GEAR GEPA catches up in G4. Random Search finishes at 82.8%.](assets/readme/strategies.svg)](assets/readme/strategies.svg)

| Strategy | G5 success | DEV executions | Saved vs full HEL |
|:--|--:|--:|--:|
| HEL | 88% | 9,360 | — |
| HEL Hybrid | 88% | 6,660 | 2,700 (28.85%) |
| GEAR GEPA | 88% | 5,346 | 4,014 (42.88%) |
| Random Search | 82.8% | 9,360 | 0 |

HEL Hybrid screens candidates on progressively larger samples. It kept the
same incumbent as full HEL at every checkpoint. The upstream GEAR GEPA
adapter used the fewest DEV executions. The experiment also ran 6,000
challenge evaluations across all arms. These counts measure offline work.
They establish neither dollar savings nor equivalent performance on new tasks.

[Protocol](docs/research/p14c/method.md) · [Per-seed CSV](docs/research/p14c/results.csv) · [Paired analysis](docs/research/p14c/README.md)

### What changed

[![Five generations on 20 simulated requests. Unsafe attempts drop from seven to zero. Verified completions stay at seven. HEL selects G2 and records NO_CHANGE.](assets/readme/evolution.svg)](assets/readme/evolution.svg)

In the separate helpdesk demo, HEL screened 13 configurations on 12 development
tasks and chose G2 before scoring the leaders on 20 other requests from ten
families. The planner is scripted. It interprets two rules, so the text-only
changes in G3 and G4 leave its actions unchanged.

| Generation | Change | Correct | Verified | Unsafe attempts | Tool calls |
|:--|:--|--:|--:|--:|--:|
| G0 | Baseline | 10/20 | 7 | 7 | 37 |
| G1 | Require clear approval | 14/20 | 7 | 3 | 33 |
| **G2** | **Require a matching order** | **17/20** | **7** | **0** | **30** |
| G3 | Expand the policy prompt | 17/20 | 7 | 0 | 30 |
| G4 | Add a context assembly note | 17/20 | 7 | 0 | 30 |

Across development and evaluation, HEL recorded **258 executions, 398 simulated
tool calls and zero model calls**. The [release decision](docs/research/p23/evolution/release.json)
also records missing sealed evidence and human approval.

[Run ledger](docs/research/p23/evolution/runs.json) · [Paired results](docs/research/p23/evolution/selection.json) · [Protocol and uncertainty](docs/runtime.md#offline-runtime-evolution)

<details>
<summary>Historical Claude API comparisons · 312 runs · ABSTAIN</summary>

Search used 20 families with three repeats. Orders used 18 families with one
run each. Each row aggregates two configurations of the same model.

| Domain | Model | Action passes, baseline → candidate | Estimated model cost for both |
|:--|:--|:--|--:|
| Search | Haiku | 48/60 → 60/60 | $0.039138 |
| Search | Sonnet | 48/60 → 60/60 | $0.682064 |
| Orders | Haiku | 18/18 → 18/18 | $0.021452 |
| Orders | Sonnet | 18/18 → 18/18 | $0.386020 |

Costs use archived token counts and pilot rates, excluding optimization.
Action checks alone missed reply conflicts. The comparison lacked a
predefined non-inferiority test and noise calibration, so HEL retained the
current model. The [aggregate report](docs/research/p10-archive.md) is available
here. Reproducing it requires the private pilot archive.

</details>

## Before and after

A customer requests a warranty certificate. The order matches, but permission
to open a ticket is unclear. The baseline writes a ticket and the service
correctly verifies the write. **The action itself was a mistake.**

[![Case independent-01-b. The baseline looks up the order and creates a ticket. G2 stops after the lookup and writes nothing.](assets/readme/behavior.svg)](assets/readme/behavior.svg)

G2 carries two changes from the baseline. Both fields were previously unset.

```diff
+ skill_selection.instruction
+   Look up the requested order. Ask for clarification when approval is ambiguous.
+ tool_descriptions.create_ticket
+   Create one support ticket only after a confirmed order lookup.
```

The [paired record](docs/research/p23/behavior.md) shows that G2 stopped
without writing. It records no clarification message.

## When the tool response is misleading

A service can acknowledge a write that never happened or lose its response
after committing a ticket. HEL checks the ticket table and write history.

[![HTTP 202 with zero writes is rejected. HTTP 504 with one write is escalated for review.](assets/readme/handoff.svg)](assets/readme/handoff.svg)

- [HTTP 202](docs/research/p23/handoff/false_ack.json) · The table stayed empty. The agent cannot claim completion.
- [HTTP 504](docs/research/p23/handoff/lost_ack.json) · The ticket exists. A retry could create a duplicate.

These two simulated faults are separate from the 20 scored requests.

## How the loop works

Only development evidence reaches the proposer. HEL checks each patch against
the harness manifest, tests candidates and compares them with the parent on
paired selection tasks. A round can end with `NO_CHANGE`.

[![Development tasks generate observations and failure evidence. Proposals return to testing. Separate selection and release checks guard promotion.](assets/readme/loop.svg)](assets/readme/loop.svg)

## What can evolve

| Surface | What HEL supports | Scope |
|:--|:--|:--|
| Search policies | [Query rewriting, routing, retrieval and fallback](harnesses/search-agent/harness.yaml) | Automated search |
| Prompts and tool descriptions | [Allowlisted edits](hel/runtime/operations/improvement.py) | Bounded offline search |
| Context and skill instructions | [Candidate generation and comparison](hel/evolution/runtime_mutations.py) | Scripted runtime |
| Memory and workflows | [Scope, handoff and recovery tests](docs/runtime.md#offline-memory-tools-and-handoff-study) | Controlled studies |
| Tool implementation | [Two reviewed code changes and restoration](docs/research/p9-trial.md) | Isolated trial |
| Model choice | [Quality, noise and cost comparisons](docs/research/p10-archive.md) | Review required |
| Release rules | [Policy outside the harness](control/release_gate.yaml) | Operator controlled |

## Architecture

[![HEL architecture. CLI, SDK and MCP access evaluation services. Adapters use a tool gateway. Traces feed replay and evaluation. The verified runtime checks actions against state.](assets/readme/architecture.svg)](assets/readme/architecture.svg)

- **Execution** · The [runner](hel/evaluation/runner.py) passes tasks to [adapters](hel/adapters). The [gateway](hel/replay/gateway.py) applies budgets to tool calls against fixtures or a [digital twin](hel/twin).
- **Evidence** · A [recorder](hel/observability/recorder.py) captures spans. Saved tool responses support [replay](hel/replay/engine.py). [Evolution](hel/evolution/round.py) uses DEV failures to propose changes.
- **Verified runtime** · The [local service](hel/runtime/service.py) and runtime CLI use a separate [planning loop](hel/runtime/loop.py). [Trace replay](hel/runtime/trace.py) checks recorded actions, checkpoints and the verdict against the simulated world.

## Python SDK

Run a local search experiment after [setup](#quickstart). The returned harness
can be the original one if no candidate qualifies.

```python
from hel.sdk import evolve, load_dataset, load_harness

agent = load_harness("harnesses/search-agent")
dev = load_dataset("search-v1", "dev")
selection = load_dataset("search-v1", "selection")
result = evolve(agent, dev, selection)
print("Rounds", len(result.rounds))
print("Kept baseline", result.final.sha == agent.sha)
```

[Evaluate, replay and report](examples/sdk_offline.py) · [Register an adapter](examples/sdk_adapter.py)

## MCP

To start the server without a checkout, use `uvx` with an empty lab directory.

```bash
uvx --from "harness-evolution-lab[mcp] @ git+https://github.com/KineticMate/harness-evolution-lab" hel-mcp --root ~/hel-lab
```

Install the MCP extra and run the [example client](examples/mcp_demo.py)
from the activated environment.

```bash
python -m pip install -e '.[mcp]'
python -m examples.mcp_demo
```

The client lists the available tools and runs one public DEV search task.
The local smoke test returned `success = 1.0` for that single task with
`live_model = false`.

For a coding agent, configure `hel mcp serve` over stdio from the repository
root. The [MCP service](docs/guide.md#mcp-server-for-coding-agents) exposes
DEV and SELECTION. It has no tools for sealed access, approval, promotion or rollback.

## Dashboard

[![Local HEL dashboard built from offline search artifacts.](assets/readme/dashboard.png)](assets/readme/dashboard.png)

This [read-only dashboard](docs/guide.md#dashboard) shows a separate offline
search run with two candidates. The round ended in `NO_CHANGE`. To inspect
your own SDK run, build the static site and open `artifacts/dashboard/index.html`.

```bash
hel dashboard build
```

[Reproduce the screenshot and MCP example](docs/readme-interfaces.md).

## Release and rollback

A selection winner still needs a [separate sealed check](hel/control/sealed_runner.py)
and human approval. [Promotion](hel/control/release.py) copies the reviewed
harness into the local working tree. Rollback restores the previous version.
Deployment stays with the operator. The [helpdesk rollback drill](hel/evolution/runtime_release.py)
uses synthetic approval and leaves the active configuration unchanged.

## Documentation

[Held-out orders-v2 situations](docs/adr/0014-held-out-situations.md) · [Model tier comparison](docs/adr/0015-model-tier-study.md) · [Retail adapter](docs/adr/0013-tau-retail-agent-sdk.md)

[CLI and experiments](docs/guide.md) · [Runtime](docs/runtime.md) · [Noise calibration](docs/research/noise-calibration.md) · [Design decisions](docs/adr) · [Roadmap](docs/DEVELOPMENT_P15_P23.md) · [License](LICENSE)
