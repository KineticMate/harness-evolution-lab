<div align="center">

<img src="assets/readme/mark.svg" width="112" alt="Hel lighthouse between code braces">

# Harness Evolution Lab

**A lighthouse for AI agents.** HEL tests changes to prompts, tools and context by replaying failures and checking what the agent actually did.

**[+28.9 pp on the Orders v1 sealed holdout](#orders-on-live-models)** · 95% CI [+16.2, +43.5] pp<br>
Claude Haiku 5.5 went from **71.1% to 100%** task success in a simulated shop. On [new situations in Orders v2](docs/adr/0014-held-out-situations.md#first-live-result), the same harness improved success from **77.8% to 99.1%**.

[![An illustrated Hel Peninsula. G0 to G4 scored 10, 14, 17, 17 and 17 correct decisions out of 20. Unsafe attempts fell from seven to zero. Verified tickets stayed at seven.](assets/readme/beacon.svg)](assets/readme/beacon.svg)

*The route along the Hel Peninsula traces the [offline helpdesk demo](#offline-helpdesk-demo). Each waypoint shows correct decisions on the same 20 simulated requests.*

[Quickstart](#quickstart) · [What actually helped?](#what-actually-helped) · [Where HEL loses](#where-hel-loses) · [Offline demo](#offline-helpdesk-demo) · [Architecture](#architecture) · [Python SDK](#python-sdk) · [MCP](#mcp) · [Dashboard](#dashboard)

**For agents** · [Start here](llms.txt) · [Results and limits (JSON)](evidence.json) · [Verify locally](AGENTS.md)

</div>

The [baseline prompt](tests/fixtures/orders-llm-agent-v0.1.0/prompts/system.md) told the agent to help the customer. The [revised prompt](harnesses/orders-llm-agent/prompts/system.md) spelled out when to cancel an order, refund a payment or open a ticket. In a [separate pilot](#giving-the-agent-the-shop-policy), simply adding the shop policy brought three Claude models to 96.7%.

## Quickstart

Run the offline helpdesk demo with Python 3.11+ on macOS or Linux. Installation may download packages. The demo needs no API key or Docker.

```bash
git clone https://github.com/KineticMate/harness-evolution-lab.git
cd harness-evolution-lab
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
hel demo
```

`hel demo` replays the [helpdesk experiment](#offline-helpdesk-demo) in a temporary directory and compares the new records byte for byte with the archive. Expect `Selected G2` and `Release NO_CHANGE`. G2 avoided unsafe attempts but completed no additional tickets. Run `hel demo tickets` to see how HEL handles two misleading tool responses.

<details>
<summary>Inspect a trace, save a new run or run the tests</summary>

Use a new directory for each evolution run.

```bash
hel runtime inspect docs/research/p23/handoff/lost_ack.json
hel runtime evolve artifacts/my-first-run
hel runtime audit-evolution docs/research/p23/evolution
```

For the development suite, run `python -m pip install -e '.[dev]'` followed by `pytest -q`. A minimal install with `pytest` skips optional integrations.

[CLI reference](docs/guide.md#cli) · [Build a custom adapter](docs/adapter-contract.md) · [Glossary](GLOSSARY.md)

</details>

## Orders on live models

When a customer asks to cancel a paid order before shipment, the agent must cancel it **and** refund the payment. HEL checks the simulated shop's final state. A reassuring reply earns no credit for a missing refund.

Claude Haiku 5.5 handled every request. The model proposing changes could read the shop rules. In the second round on Orders v1, HEL selected a compact decision table and shorter tool descriptions. We carried that harness into Orders v2 unchanged.

| Sealed evaluation | Tasks / families | Baseline → revised | Gain in percentage points (95% CI) |
|:--|--:|--:|--:|
| [Orders v1](docs/guide.md#model-backed-agent-on-the-twin) | 105 / 35 | 71.1% → 100% | **+28.89** [+16.19, +43.49] |
| [Orders v2](docs/adr/0014-held-out-situations.md) | 225 / 75 | 74.5% → 99.7% | **+25.19** [+16.74, +34.81] |
| ↳ V2 situations the loop never saw | 75 / 25 | 77.8% → 99.1% | **+21.33** [+6.67, +37.33] |

We ran each harness three times per task and computed paired bootstrap intervals over task families. The last row covers a subset of v2. Its gains came from requests involving two orders and cases with instructions embedded in order notes.

**What was held out?** V1 used new orders and phrasings of familiar requests. V2 also reserved five categories from both tuning and selection. Its author had seen the winning prompt. The [public results](evidence.json) summarize archived API runs against the simulator. The original model responses are unavailable in this repository.

## What actually helped?

HEL automates the search for a better harness. To see how much that search contributed, we compared the selected harness with simpler alternatives on the same tasks.

### Giving the agent the shop policy

In a separate [30-task pilot](docs/adr/0015-model-tier-study.md#third-arm-the-policy-as-written) on the Orders v2 selection set, we added the written shop policy to the baseline without prescribing the steps to follow.

| Claude model | Baseline | Policy alone | Revised harness |
|:--|--:|--:|--:|
| Haiku 5.5 | 80.0% | 96.7% | 100% |
| Sonnet 5.5 | 83.3% | 96.7% | 100% |
| Opus 5.5 | 76.7% | 96.7% | 100% |

One ambiguous task accounted for the remaining gap on all three models. The customer asked whether cancellation was still possible. Should the agent answer the question or open a ticket? The policy allowed both interpretations. The 95% interval for the gain over policy alone was **0 to 10 pp** on each model. We cannot attribute the full holdout gain to automated search.

### Tool calling on live models

Sol proposed instructions and Terra scored them on 100 development tasks. We froze the selected harness (F21) before testing it on two custom [BFCL v4 samples](docs/research/bfcl/README.md). Each sample contained 100 single-turn questions with two responses per model and configuration. We graded proposed calls and arguments without executing the tools.

| Model | Sample A · baseline → F21 | Sample B · baseline → F21 |
|:--|--:|--:|
| GPT-6.1 Terra | 172 → **186** / 200 | 177 → **186** / 200 |
| GPT-6.2 Sol | 157 → **181** / 200 | 143 → **180** / 200 |
| Errors across both models | 71 → **33** / 400 | 80 → **34** / 400 |

On sample B we separated the evolved instruction (P), fixed tool-use rules (S) and planning guidance selected for the request and tool schema (R). Each column counts correct responses out of 200.

| Configuration | Terra | Sol |
|:--|--:|--:|
| Baseline | 177 | 143 |
| Evolved instruction alone (P) | 182 | 165 |
| Fixed rules alone (S) | 182 | 173 |
| Rules and routing (SR) | 183 | 171 |
| Rules, routing and evolved instruction (PSR) | 186 | 180 |
| Full F21 with validation | 186 | 180 |

On Sol, fixed rules alone scored higher than the evolved instruction alone. Adding the instruction to SR yielded nine more correct responses on Sol and three on Terra. Those are descriptive comparisons. Validation triggered no retries and reused the same responses.

After Holm correction across six comparisons, the full harness beat the baseline on Sol (p = 0.000105). The result on Terra was inconclusive (p = 0.359). Neither model showed a clear advantage for the full harness over P alone (Sol p = 0.066, Terra p = 0.438).

[All 11 configurations](docs/research/bfcl/README.md#b--component-study) · [Task grades](docs/research/bfcl/grades.csv) · [Harness code](scripts/bfcl_full.py)

Check the archived summaries and recompute the BFCL statistics with Python 3.11+. These commands make no API calls. The grades support an arithmetic check but cannot authenticate the original responses.

```bash
python3 scripts/evidence.py --check
python3 docs/research/bfcl/check.py
```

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
current model. Reproducing the [aggregate report](docs/research/p10-archive.md) requires the private pilot archive.

</details>

## Where HEL loses

**GEAR's GEPA adapter used 42.88% fewer development executions than full HEL** to finish at the same score on product search. All four strategies started from the same harness. We compared them after five generations across five seeds, each using the same 50 known challenge questions.

[![Offline product search across G0 to G5. HEL and Hybrid overlap throughout. GEAR GEPA catches up in G4. Random Search finishes at 82.8%.](assets/readme/strategies.svg)](assets/readme/strategies.svg)

| Strategy | G5 success | DEV executions | Saved vs full HEL |
|:--|--:|--:|--:|
| HEL | 88% | 9,360 | — |
| HEL Hybrid | 88% | 6,660 | 2,700 (28.85%) |
| GEAR GEPA | 88% | 5,346 | 4,014 (42.88%) |
| Random Search | 82.8% | 9,360 | 0 |

HEL and Hybrid reached 44/50 in generation three. GEAR reached it in generation four and used the fewest DEV executions over the full five generations. Hybrid screened candidates on progressively larger samples and kept the same winner as HEL at every checkpoint.

We counted candidate–task executions, with 6,000 challenge evaluations tracked separately. These counts measure offline work. We did not measure API savings or test equivalence on new questions.

[Protocol](docs/research/p14c/method.md) · [Per-seed CSV](docs/research/p14c/results.csv) · [Paired analysis](docs/research/p14c/README.md)

## Offline helpdesk demo

This demo uses a **scripted planner and zero model calls**. Ten requests authorize a ticket and ten require the agent to abstain. G2 avoided seven unsafe attempts. It still completed only seven of the ten authorized tickets.

| Generation | Change | Correct | Verified | Unsafe attempts | Tool calls |
|:--|:--|--:|--:|--:|--:|
| G0 | Baseline | 10/20 | 7 | 7 | 37 |
| G1 | Require clear approval | 14/20 | 7 | 3 | 33 |
| **G2** | **Require a matching order** | **17/20** | **7** | **0** | **30** |
| G3 | Expand the policy prompt | 17/20 | 7 | 0 | 30 |
| G4 | Add a context assembly note | 17/20 | 7 | 0 | 30 |

HEL screened 13 configurations on 12 development tasks and selected G2 before scoring any generation on the 20 requests above. The planner understands only two rules, so the wording changes in G3 and G4 had no effect. The [release decision](docs/research/p23/evolution/release.json) was **NO_CHANGE**. Verified completion did not improve, and the run lacked both sealed evidence and human approval.

<details>
<summary>Watch the offline run and inspect the 258 recorded executions</summary>

[![Five generations on 20 simulated requests. Unsafe attempts drop from seven to zero. Verified completions stay at seven. HEL selects G2 and records NO_CHANGE.](assets/readme/evolution.svg)](assets/readme/evolution.svg)

[Run ledger](docs/research/p23/evolution/runs.json) · [Paired results](docs/research/p23/evolution/selection.json) · [Protocol and uncertainty](docs/runtime.md#offline-runtime-evolution)

</details>

### Before and after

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

In the [paired record](docs/research/p23/behavior.md), G2 stopped after looking up the order. It never asked the customer for clarification.

### When the tool response is misleading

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

The client lists the available tools and runs one public DEV search task with `live_model = false`.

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

[Glossary](GLOSSARY.md) · [Verification guide](AGENTS.md) · [Apache 2.0](LICENSE)

[Held-out orders-v2 situations](docs/adr/0014-held-out-situations.md) · [Model tier comparison](docs/adr/0015-model-tier-study.md) · [Retail adapter](docs/adr/0013-tau-retail-agent-sdk.md)

[CLI and experiments](docs/guide.md) · [Runtime](docs/runtime.md) · [Noise calibration](docs/research/noise-calibration.md) · [Design decisions](docs/adr) · [Roadmap](docs/DEVELOPMENT_P15_P23.md)
