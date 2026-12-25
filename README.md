<div align="center">

<img src="assets/readme/mark.svg" width="112" alt="Hel lighthouse between code braces">

# Harness Evolution Lab

[![PyPI](https://img.shields.io/pypi/v/harness-evolution-lab.svg)](https://pypi.org/project/harness-evolution-lab/) [![Tests](https://github.com/KineticMate/harness-evolution-lab/actions/workflows/checks.yaml/badge.svg)](https://github.com/KineticMate/harness-evolution-lab/actions/workflows/checks.yaml) [![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

**How much of agent performance comes from the model, and how much comes from the harness?**

HEL is a framework-free Python framework for **evaluating, debugging and improving AI agent harnesses**. It treats changes to prompts, tool descriptions and context policies like code: deterministic tool replay, independent state verification instead of trusting model claims or HTTP status codes, pre-call USD spend control, family-clustered regression testing and release engineering where `NO_CHANGE` is a first-class outcome.

On the [Orders v1 sealed holdout](#orders-on-live-models), Claude Haiku 5.5 improved from **71.1% to 100%** in a simulated shop. Only the harness changed.

Then we tried to prove ourselves wrong. In a [separate 30-task Orders v2 pilot](#shop-policy), giving Haiku the shop policy alone raised success from **80.0% to 96.7%**. The evolved harness reached 100%. One ambiguous task explained the difference.

[![Orders results. Claude Haiku 5.5 on a simulated order service. Orders v1 sealed holdout rises from 71.1% to 100%. Orders v2 rises from 74.5% to 99.7%. A policy-only pilot reaches 96.7%.](assets/readme/orders.svg)](assets/readme/orders.svg)

[Check your agent](#check-your-own-agent) · [Orders](#orders-on-live-models) · [What helped?](#what-actually-helped) · [WANDS](#when-should-a-search-agent-split-a-request) · [tau-bench](#hel-and-dspy-gepa-on-tau-bench-retail) · [Runtime](#runtime-plan-act-verify) · [Quickstart](#quickstart) · [Where HEL loses](#where-hel-loses) · [Architecture](#architecture) · [Offline demo](#offline-helpdesk-demo) · [SDK](#python-sdk) · [MCP](#mcp) · [Limits](#limitations-and-reproducibility)

**For agents** · [Start here](llms.txt) · [Results and limits (JSON)](evidence.json) · [Verify locally](AGENTS.md)

</div>

## Check your own agent

You changed a prompt, a tool or some code of your agent. Did it help? `hel check` runs your last commit and your current files on the same tasks and gives one verdict: `BETTER`, `WORSE` or `NOT ENOUGH EVIDENCE`.

```yaml
# hel.yaml, next to your agent
agent: python3 agent.py   # any command that reads one task as JSON and prints one answer as JSON
tasks: tasks.jsonl        # your tasks: 20 different situations are a good start
```

```text
$ hel check
BETTER
Difference in correct runs: +29.2 percentage points, 95% interval from +8.3 to +50.0.
Tasks: 8 improved, 1 worse, 15 unchanged.
```

This output, here shortened, comes from the small offline example in the guide. It shows how a check works, not how good HEL is. HEL lists the runs before it starts and waits for your yes. Your agent's tools are real, so use test accounts.

**[Start with the example, offline and free](docs/check.md#a-first-check)** · [Connect your agent](docs/check.md#how-do-i-connect-my-own-agent) · [When a verdict can be wrong](docs/check.md#where-can-hel-mislead-me)

`hel check` is a preview and needs people who try it on a real agent. [Tell us what happened](https://github.com/KineticMate/harness-evolution-lab/issues/new?template=hel-check.yml), also if you gave up.

## Orders on live models

When a customer cancels a paid order before shipment, the agent must cancel the order **and** refund each captured payment. HEL checks the simulated shop’s final state. A missing refund fails the task.

The [baseline prompt](tests/fixtures/orders-llm-agent-v0.1.0/prompts/system.md) told Haiku to follow the customer's request but omitted the refund rule the grader checks. The proposer could read the shop policy. HEL selected a [decision table](harnesses/orders-llm-agent/prompts/system.md) and shorter tool descriptions on v1, then tested the same harness on v2.

| Sealed evaluation | Tasks / families | Baseline → revised | Gain with 95% CI |
|:--|--:|--:|--:|
| [Orders v1](docs/guide.md#model-backed-agent-on-the-twin) | 105 / 35 | 71.1% → 100% | **+28.9 pp** [+16.2, +43.5] |
| [Orders v2](docs/adr/0014-held-out-situations.md) | 225 / 75 | 74.5% → 99.7% | **+25.2 pp** [+16.7, +34.8] |
| ↳ v2 subset · new situations | 75 / 25 | 77.8% → 99.1% | **+21.3 pp** [+6.7, +37.3] |

V1 varied the wording and orders for familiar requests. V2 also held back five request categories from tuning and selection. Each harness ran three times per task. We computed paired bootstrap intervals over task families. [Source data](docs/research/orders/aggregates.json)

## What actually helped?

How much of the gain could we get just by giving the agent the rules?

### Shop policy

In a separate [30-task pilot](docs/adr/0015-model-tier-study.md#third-arm-the-policy-as-written) on the Orders v2 selection set, we added the written shop policy to the baseline without prescribing the full turn-by-turn plan.

| Claude model | Baseline | Policy alone | Revised harness |
|:--|--:|--:|--:|
| Haiku 5.5 | 80.0% | 96.7% | 100% |
| Sonnet 5.5 | 83.3% | 96.7% | 100% |
| Opus 5.5 | 76.7% | 96.7% | 100% |

The policy alone accounted for most of the gain in this pilot. One ambiguous question about a shipped order accounted for the remaining 3.3 pp (95% CI 0 to 10). When the customer asked “Can I still cancel?”, the policy-only agent answered the question. The grader expected a ticket.

### Tool calling

GPT-6.2 Sol proposed instructions and GPT-6.1 Terra scored them on 100 development tasks. We froze the selected harness (F21) and tested its components on [BFCL v4 sample B](docs/research/bfcl/README.md#b--component-study). Each cell counts correct tool proposals or abstentions out of 200 responses (100 questions, two runs each).

| Configuration | Terra | Sol |
|:--|--:|--:|
| Baseline | 177 | 143 |
| Evolved instruction P | 182 | 165 |
| Fixed rules S | 182 | 173 |
| Rules and routing SR | 183 | 171 |
| Full F21 (rules, routing, P and validation) | 186 | 180 |

Fixed rules outscored P alone on Sol. Adding P to SR yielded nine more correct responses on Sol and three on Terra. Validation triggered no retries. Full F21 beat baseline on Sol after Holm correction, p < 0.001. Terra was inconclusive (p = 0.36). Neither model showed a clear advantage for Full over P alone (Sol p = 0.066, Terra p = 0.44).

[All 11 configurations](docs/research/bfcl/README.md#b--component-study) · [Task grades](docs/research/bfcl/grades.csv) · [Harness code](scripts/bfcl_full.py)

<details>
<summary>Historical Claude comparison · 312 runs · ABSTAIN</summary>

The comparison used 20 search families with three repeats and 18 orders families with one run. It ended in `ABSTAIN` because action checks missed reply conflicts and the study lacked a predefined non-inferiority test.

| Domain | Model | Action passes, baseline → candidate | Estimated cost for both |
|:--|:--|:--|--:|
| Search | Haiku | 48/60 → 60/60 | $0.04 |
| Search | Sonnet | 48/60 → 60/60 | $0.68 |
| Orders | Haiku | 18/18 → 18/18 | $0.02 |
| Orders | Sonnet | 18/18 → 18/18 | $0.39 |

[Aggregate report](docs/research/p10-archive.md)

</details>

## When should a search agent split a request?

A shopper asks for three things. One search can fill all five slots with variations of the same product. HEL can split the request, search for each item and [merge the results](hel/adapters/search/protected_merge.py). We measured how often the top five covered all three items.

We combined historical [Wayfair WANDS](https://github.com/wayfair/WANDS) queries into 60 synthetic lists and rewrote each list. The agent searched 42,994 products offline. A list counted as complete only if the top five included an **Exact** match for each of its three items.

| Complete lists out of 60 · mean of five seeds | G0 | G1 | G2 | G3 | G4 | G5 |
|:--|--:|--:|--:|--:|--:|--:|
| Fixed | 1 | 1 | 1 | 1 | 1 | 1 |
| HEL Hybrid | 1 | 15.2 | 15.2 | 14.8 | 14.8 | 14.8 |
| HEL Adaptive | 1 | 12.2 | 15.8 | 15.4 | 15.4 | 15.4 |
| GEAR GEPA | 1 | 16 | 16.4 | 16.2 | 16.2 | 16.2 |

The table tracks candidates before release checks. Stopped runs keep their last score. GEAR and HEL shared a proposal engine. The best of six hand-set strategies scored **17/60** by taking turns across the split results.

**Did the new splitters help?** Hybrid chose the [new parser](hel/adapters/search/intent_segments.py) in all five runs. It completed 14.8 lists versus 3.4 for the previous Hybrid on the same wording. We also changed the training examples, merge options and search budget.

With those changes and the old splitters, Hybrid completed 13.8 lists. The difference was one list on average, **+1.7 pp** (paired 95% CI −3.0 to +6.7). The interval includes zero.

**Why keep the original policy?** Every first-generation Hybrid winner lost a previously covered item on ten development requests. The [release check](hel/evolution/family_gate.py) rejected all 22 distinct candidates across [58 reviews](docs/research/wands-intents/reviews.csv). The installed policy stayed at 1/60.

[Study and controls](docs/research/wands-intents/README.md) · [150 checkpoints](docs/research/wands-intents/results.csv) · [Paired counts](docs/research/wands-intents/paired.csv) · [Verify locally](docs/research/wands-intents/README.md#verify-the-published-results)

## HEL and DSPy GEPA on tau-bench Retail

**With the store policy open to editing, HEL and DSPy GEPA both scored above every run of the unchanged agent. We could not separate the two.** The unchanged agent passed 13, 14 and 10 of 62 held-out tasks in three runs. HEL's harnesses passed 18 and 19, and GEPA's passed 20. Each search used about 300 scored runs.

| Harness | Passed of 62 | Fixed / broken | Change with 95% CI |
|:--|--:|--:|--:|
| Baseline, first run | 13 | | |
| DSPy GEPA, prompt only | 13 | 4 / 4 | 0.0 pp [−8.5, +9.4] |
| Fixed repair, no search | 17 | 8 / 4 | +6.5 pp [−6.1, +19.1] |
| HEL, full DEV scoring | 18 | 7 / 2 | +8.1 pp [0.0, +15.2] |
| HEL, coupled minibatch | 19 | 9 / 3 | +9.7 pp [0.0, +20.3] |
| DSPy GEPA, prompt and policy | 20 | 11 / 4 | +11.3 pp [+1.6, +21.1] |

Each row is compared with the first baseline run. The intervals move if another run is used.

**What mattered here?** The largest difference came from the policy file. GEPA passed 20 with it open and 13 without it. That is one search each, so it is a lead to test, not a proven effect.

**Who won?** Nobody yet. HEL, GEPA and the fixed repair finished within three tasks of each other, and the unchanged agent alone moved by four. On the five tasks where the right action is to change nothing, every harness in the table passed three or four, which is too few to compare safety.

**What limits this?** Each improved harness ran once. No optimizer saw the 62 tasks, but we added the policy-open GEPA run and three of our four HEL versions after seeing the first scores on them. Two HEL versions are not in the table: a [search that found no improvement](docs/research/p49-minibatch-tau.md) and an [18-task run](docs/research/p50-navskill-notebook-tau.md) whose policy came out truncated.

Tasks, tools and store policy come from Sierra's [τ-bench](hel/adapters/tau_retail/data/SOURCE.md). Our [single-turn variant](docs/adr/0013-tau-retail-agent-sdk.md) gives the agent the customer's whole request at once, so **these scores are not comparable with the τ-bench leaderboard**. The agent ran on `gpt-4o-mini`, and `gpt-4o` proposed the edits for both optimizers.

[Method, costs and corrections](docs/research/p48-tau-bench-sota.md) · [Coupled minibatch](docs/research/p49-coupled-minibatch-tau.md) · [Task-level results](docs/research/p48-tau-bench-sota)

## Runtime: plan, act, verify

The runtime does not accept the agent's claim of success. A separate verifier checks the simulated world and the write history before a task counts as done.

- **Loop** · In the [helpdesk example](hel/runtime/handoff.py), the [loop](hel/runtime/loop.py) checks cost estimates before dispatch and charges the costs reported on receipts, including failed attempts. With a capability registry configured, each write requires a declared write capability and matching idempotency keys on the action and receipt.
- **Delivery faults** · A ticket API that returns HTTP 202 without a commit is rejected. A write confirmed after an HTTP 504 goes to reconciliation, not to a blind retry. [Nine fault variants](docs/runtime.md#handoff-outcomes) replay identically from recorded tool cassettes.
- **Memory** · [Scoped memory](hel/runtime/memory.py) keys each record by tenant, workspace, user, agent and dataset version. Stale, conflicting or other-user preferences lead to a clarifying question, not an action. Memory text stays untrusted.
- **Skills** · [Skill packages](hel/runtime/skills.py) are data only, with no code loader or callbacks. The runtime keeps all execution capabilities. In the [skill comparison](docs/runtime.md#reading-the-results), a handoff skill alone raised DEV from 3/6 to 4/6 but proposed three unsafe actions across DEV and the public challenge. Adding a clarification skill reached 6/6 with none.
- **Slack** · An [offline Slack adapter](hel/runtime/slack.py) checks HMAC signatures, rejects stale events and maps each event to a memory scope.

```bash
hel demo tickets
```

This evidence is offline. It uses scripted planners, synthetic signatures and a stub transport. It tests fault paths, not model quality. [Runtime guide](docs/runtime.md)

## Origin

The method was first used on the product search of an online shop (private code). A
loop there proposed a change, measured it against a local replica of production and gave
a verdict: keep, revert or invalid. It merged nothing itself. In November 2026 it ran 67
experiments: 1 kept, 57 reverted, 9 invalid.

Each retrospective of that loop turned a repeated failure into a mechanism. Three
examples: a phrase that six rejected hypotheses had targeted left the proposer's evidence
and went to a person; a run that was invalid through a fault of the environment got a
retry command; a candidate that broke a test was still measured.

Harness Evolution Lab is the general form of that loop: a proposer that sees only DEV
failures, a held-out split, guard metrics and a gate that is allowed to say no. None of
those 67 experiments ran on this code, and no result of that system is reported here.

## Quickstart

Run the offline helpdesk demo with Python 3.11+ on macOS or Linux. It needs no API key, Docker or checkout.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install harness-evolution-lab
hel demo
hel demo tickets
```

You can also install from GitHub with `python -m pip install git+https://github.com/KineticMate/harness-evolution-lab.git@v0.2.0`.

Expect `Selected G2` and `Release NO_CHANGE`. G2 prevented unsafe writes but completed no additional tickets. The second command replays an HTTP 202 without a committed write and an HTTP 504 after a write. [See the replay](#offline-helpdesk-demo).

To run it once with uv, use the following command.

```bash
uvx --from harness-evolution-lab hel demo
```

After installing the CLI, create an editable lab in a new or empty directory. With no arguments, `hel init` uses the current directory.

```bash
hel init my-hel-lab
cd my-hel-lab
hel eval smoke
```

<details>
<summary>Develop from a checkout</summary>

```bash
git clone https://github.com/KineticMate/harness-evolution-lab.git
cd harness-evolution-lab
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
pytest -q
```

</details>

<details>
<summary>Inspect traces and audit a run from the repository root</summary>

```bash
hel runtime inspect docs/research/p23/handoff/lost_ack.json
hel runtime evolve artifacts/my-first-run
hel runtime audit-evolution docs/research/p23/evolution
```

`hel runtime inspect` accepts an exported trace path. [CLI reference](docs/guide.md#cli) · [Adapter contract](docs/adapter-contract.md) · [Glossary](GLOSSARY.md)

</details>

## Where HEL loses

**Write the rules down first.** On Orders v2, the shop policy alone took Haiku from 80.0% to 96.7%. On the SQL repairs below, a fixed checklist beat HEL's search. Then use HEL to measure whether a change helps, what it breaks and whether to ship it.

**A fixed repair beat HEL's search on SQL.** On 20 unseen dbt model repairs with `gpt-4o-mini`, a SQL checklist with error feedback and one retry, written before the test, solved all 20. HEL's proposer had similar SQL hints, but none of its five edits improved the ten development tasks. HEL returned `NO_CHANGE` and stayed at the baseline's 14 of 20, **30 pp behind** (paired 95% CI 10 to 50). [Failure analysis](docs/research/p47-roadmap-live-evolution.md)

**GEAR's GEPA adapter needed fewer runs.** On a separate 50-question search fixture, it used 43% fewer DEV executions than full HEL and ended at the same 88% score. The four strategies started from the same harness and ran for five generations across five seeds.

[![Offline product search across G0 to G5. HEL and Hybrid overlap throughout. GEAR GEPA catches up in G4. Random Search finishes at 82.8%.](assets/readme/strategies.svg)](assets/readme/strategies.svg)

| Strategy | G5 success | DEV executions | Saved vs full HEL |
|:--|--:|--:|--:|
| HEL | 88% | 9,360 | — |
| HEL Hybrid | 88% | 6,660 | 2,700 (29%) |
| GEAR GEPA | 88% | 5,346 | 4,014 (43%) |
| Random Search | 82.8% | 9,360 | 0 |

GEAR reached 44/50 one generation after HEL. The strategies ran offline on the same product-search questions.

[Protocol](docs/research/p14c/method.md) · [Per-seed CSV](docs/research/p14c/results.csv) · [Paired analysis](docs/research/p14c/README.md)

## How the loop works

From a [repository checkout](docs/optimization-goals.md), choose `quality`, `cost`, `latency`, `safety` or `balanced` as the optimization goal (for example `hel evolve --objective cost --probe-dev`).

The proposer sees failures on development tasks. HEL validates each patch against the harness manifest, evaluates candidates on paired selection tasks and keeps the original harness if no candidate qualifies.

[![Development tasks generate observations and failure evidence. Proposals return to testing. Separate selection and release checks guard promotion.](assets/readme/loop.svg)](assets/readme/loop.svg)

[Search policies](harnesses/search-agent/harness.yaml) · [Prompt and tool edits](hel/runtime/operations/improvement.py) · [Context and skills](hel/evolution/runtime_mutations.py) · [Isolated tool trial](docs/research/p9-trial.md) · [Release rules](control/release_gate.yaml)

## Architecture

[![HEL architecture. CLI, SDK and MCP access evaluation services. Adapters use a tool gateway. Traces feed replay and evaluation. The verified runtime checks actions against state.](assets/readme/architecture.svg)](assets/readme/architecture.svg)

- **Execution** · The [runner](hel/evaluation/runner.py) passes tasks to [adapters](hel/adapters). The [gateway](hel/replay/gateway.py) applies budgets to fixtures or a [digital twin](hel/twin).
- **Evidence** · A [recorder](hel/observability/recorder.py) captures spans. Replays use saved tool responses. [Evolution](hel/evolution/round.py) proposes changes from DEV failures.
- **Verified runtime** · The [local service](hel/runtime/service.py) and runtime CLI record actions, checkpoints and state-based verdicts.

The evaluation harness (`hel/evaluation`, `ToolGateway`) wraps external or model-backed adapters for replay, paired testing and evolution. The verified runtime (`hel/runtime`) is a framework-free reference loop (plan, act, verify) that can run standalone (`hel demo`) or inside the main evaluation runner via [runtime_bridge.py](hel/adapters/runtime_bridge.py) (`runtime-helpdesk`), separating pre-dispatch write authorization, independent state verification and external task scoring while preserving cassette `event_playback` and `checkpoint_fork`. See [Architecture and information flow](docs/architecture.md), [examples/runtime_bridge.py](examples/runtime_bridge.py) and [examples/repair_order.py](examples/repair_order.py).

### Where to read the code

Core framework code is small; the rest of the repository holds frozen research studies and reproducibility scripts.

| Area | Start here | What it owns |
|:--|:--|:--|
| Replay & harness core | [hel/core](hel/core), [gateway.py](hel/replay/gateway.py) | Versioned manifests, SHA snapshots, budgeted tool calls and cassette replay |
| Spend & release control | [spend.py](hel/control/spend.py), [release.py](hel/control/release.py) | Thread-safe pre-call USD reservations, sealed holdout handoff, approval and rollback |
| Evolution loop | [patcher.py](hel/evolution/patcher.py), [round.py](hel/evolution/round.py) | Allowlisted diff materialization, DEV evidence, screening and paired selection |
| Verified runtime | [loop.py](hel/runtime/loop.py), [handoff.py](hel/runtime/handoff.py), [runtime_bridge.py](hel/adapters/runtime_bridge.py) | Reference plan–act–verify loop with write idempotency, delivery-fault checks and runner bridge |
| External interfaces | [service.py](hel/mcp/service.py), [api.py](hel/sdk/api.py) | Spend-guarded stdio MCP server (DEV/SELECTION only) and local deterministic Python SDK |
| Research archive | [hel/studies](hel/studies), [scripts](scripts), [docs/research](docs/research/README.md) | Archived study runners, grade verifiers and reproducibility records (not needed to use core HEL) |

## Offline helpdesk demo

This separate demo uses a **scripted planner and zero model calls**. Ten requests authorize a ticket and ten require abstention. G2 removed seven unsafe attempts. It completed the same seven authorized tickets as the baseline, so the release was `NO_CHANGE`.

[![A geographic route along the Hel Peninsula for the offline helpdesk demo. The waypoints identify stages G0 through G4. Results appear in the table below.](assets/readme/beacon.svg)](assets/readme/beacon.svg)

| Generation | Change | Correct | Verified | Unsafe attempts |
|:--|:--|--:|--:|--:|
| G0 | Baseline | 10/20 | 7 | 7 |
| G1 | Clear approval | 14/20 | 7 | 3 |
| **G2** | **Matching order** | **17/20** | **7** | **0** |
| G3 | Expanded policy prompt | 17/20 | 7 | 0 |
| G4 | Context assembly note | 17/20 | 7 | 0 |

HEL screened 13 configurations on 12 development tasks before scoring the 20 requests above. The scripted planner understands two rules. Wording changes in G3 and G4 had no effect.

[Generation log](assets/readme/evolution.svg) · [Behaviour trace](assets/readme/behavior.svg) · [Run ledger](docs/research/p23/evolution/runs.json) · [Release decision](docs/research/p23/evolution/release.json)

<details>
<summary><code>hel demo tickets</code> found zero writes after HTTP 202 and one after HTTP 504.</summary>

![HEL rejects an unverified ticket and escalates the confirmed write for reconciliation after a timeout.](assets/readme/handoff.svg)

</details>

## Python SDK

```python
from hel.sdk import evolve, load_dataset, load_harness

agent = load_harness("harnesses/search-agent")
dev = load_dataset("search-v1", "dev")
selection = load_dataset("search-v1", "selection")
result = evolve(agent, dev, selection)
print("Kept baseline", result.final.sha == agent.sha)
```

The public SDK is local-first and accepts deterministic offline adapters only; live model runs go through the CLI (`hel eval` / `hel evolve --budget-usd`) or the spend-guarded MCP server.

[Evaluate, replay and report](examples/sdk_offline.py) · [Register an adapter](examples/sdk_adapter.py)

## MCP

```bash
uvx --from "harness-evolution-lab[mcp]" hel-mcp --root ~/hel-lab
```

`hel-mcp` seeds an empty `--root` with the public example lab. The [MCP service](docs/guide.md#mcp-server-for-coding-agents) exposes DEV and SELECTION. Sealed evaluation, approval, promotion and rollback remain operator steps.

## Dashboard and release

```bash
hel dashboard build
```

The [read-only dashboard](docs/guide.md#dashboard) shows a [separate offline search run](assets/readme/dashboard.png). A [promotion](hel/control/release.py) requires a sealed check and human approval. Rollback restores the previous harness. Locally, `hel release check` runs the sealed split in a separate subprocess gated by `HEL_TRUSTED_RELEASE_RUNNER`; that env check is a local process convention, whereas production isolation requires mounting `HEL_SEALED_DIR` only inside a dedicated release CI job.

## Limitations and reproducibility

- Orders uses a simulated shop. The v2 author had seen the winning prompt.
- The BFCL samples grade proposed calls without executing tools. We did not compare against an expert-written harness.
- The tau-bench study is a single-turn variant with one run per improved harness. We scored four HEL versions on the same 62 tasks.
- WANDS uses new wording for previously studied query groups. It measures offline retrieval, with no live model calls or purchase outcomes.
- Gains varied by model. Offline execution counts cannot predict production costs or performance on new traffic.

From the repository root, these offline checks verify the published summaries, recompute BFCL statistics from task grades and recalculate WANDS intervals from paired counts. The public archive omits the original API responses, so it cannot independently authenticate or regrade those calls.

```bash
python3 scripts/evidence.py --check
python3 docs/research/bfcl/check.py
python3 docs/research/wands-intents/verify.py
```

[Rebuild the illustrations](docs/research/p23/README.md#rebuild-the-readme-illustrations) · [Reproduce the dashboard](docs/readme-interfaces.md) · [Evidence index](evidence.json)

## Documentation

[Architecture](docs/architecture.md) · [Roadmap](ROADMAP.md) · [Glossary](GLOSSARY.md) · [Verification guide](AGENTS.md) · [Orders v2](docs/adr/0014-held-out-situations.md) · [Model tier study](docs/adr/0015-model-tier-study.md) · [Runtime](docs/runtime.md) · [Research records](docs/research/README.md) · [Design decisions](docs/adr) · [Original brief](docs/origin/README.md)

---

Built by [Mateusz Kin](https://github.com/KineticMate) · [Apache 2.0](LICENSE) · [Copyright and credits](NOTICE)
