# Architecture and Information Flow

HEL is designed around explicit **trust and information boundaries**: development data can inform proposals, held-out selection data can reject or select candidates, sealed data can only emit aggregate pass/fail metrics in an isolated process, and no agent claim or HTTP status code counts as completion without independent state verification.

## 1. System map and trust boundaries

```mermaid
flowchart TB
    subgraph IF["Interfaces"]
        CLI["hel CLI (hel/cli.py)"]
        SDK["Python SDK (hel/sdk/api.py)\nlocal-first, deterministic"]
        MCP["MCP stdio (hel/mcp/service.py)\nDEV + SELECTION, spend-guarded"]
        DASH["Static Dashboard (hel/dashboard/)"]
    end

    subgraph EVAL["Evaluation & Replay Plane"]
        RUNNER["Runner (hel/evaluation/runner.py)\ncache, repeats, ThreadPool"]
        ADAPTER["AgentAdapter (hel/adapters/*)\nsearch, orders, *_llm, runtime-helpdesk, tau-retail"]
        GW["ToolGateway (hel/replay/gateway.py)\nlive | replay | fork + budgets"]
        TWIN["World / Digital Twin (hel/twin/world.py)\nper-run state, checkpoints, perturbations"]
        REC["TraceRecorder + Capsule\nspans.jsonl, cassette.jsonl, world.json"]
        SCORE["Scorers + Paired Stats\nfamily-clustered bootstrap"]
    end

    subgraph RT["Reference Runtime (plan-act-verify)"]
        LOOP["AgentRuntime (hel/runtime/loop.py)\ncapabilities, idempotency, limits"]
        BRIDGE["RuntimeBridge (hel/adapters/runtime_bridge.py)\nWriteAuthorizer + GatewayExecutor + verify_state"]
    end

    subgraph EVO["Evolution Loop (DEV -> Proposals)"]
        EVID["analyze_repeats (hel/evolution/evidence.py)\nDEV failure clusters (untrusted data)"]
        EXP["ExperienceScope (hel/evolution/experience.py)\nDEV history scoped by harness SHA"]
        PROP["Proposer (heuristic | LLMProposer | OPRO)\n--proposer-model + per-instance prices"]
        PATCH["Patcher (hel/evolution/patcher.py)\nallowlist, max_lines, SHA snapshot"]
        SCREEN["Screening (full | staged | hybrid | adaptive)"]
        SEL["Selection Gate (hel/evolution/selection.py)\nconstraints -> CI95 > 0 -> WINNER | NO_CHANGE"]
    end

    subgraph CTRL["Control & Release Plane (operator-only)"]
        SPEND["SpendLedger (hel/control/spend.py)\npre-call USD reservation"]
        SEAL["sealed_runner.py (subprocess)\nHEL_TRUSTED_RELEASE_RUNNER + max 5 queries"]
        REL["release.py: approve / rollback\nPR_BODY.md + human reviewer"]
        SHAD["shadow.py: stream vs previous champion\nauto-rollback without gold labels"]
        MDEC["model_decision.py + routing.py\nnon-inferiority + Pareto frontier"]
    end

    CLI --> RUNNER
    CLI --> LOOP
    CLI --> REL
    SDK --> RUNNER
    MCP --> RUNNER
    MCP --> SEL
    REC --> DASH

    RUNNER --> ADAPTER
    ADAPTER --> GW
    BRIDGE -. "adapts AgentRuntime" .-> ADAPTER
    BRIDGE --> LOOP
    LOOP --> BRIDGE
    GW --> TWIN
    GW --> REC
    GW -. "reserve before API call" .-> SPEND
    RUNNER --> SCORE

    SCORE -- "DEV only" --> EVID
    EVID --> PROP
    EXP --> PROP
    PROP -. "reserve before API call" .-> SPEND
    PROP --> PATCH
    PATCH --> SCREEN
    SCREEN --> RUNNER
    SCORE -- "paired SELECTION" --> SEL
    SEL -- "WINNER only" --> SEAL
    SEAL -- "aggregates only" --> REL
    REL --> SHAD
```

Core packages under `hel/` are decoupled from archived study code in `hel/studies/`; this boundary is enforced in CI by [test_core_boundaries.py](../tests/test_core_boundaries.py).

## 2. Information flow in evolution and release

Data flow is strictly one-way across splits: nothing computed on `SELECTION` or `SEALED` is ever passed back into a proposer prompt or experience store.

```mermaid
flowchart LR
    DEV[("DEV split\n(public)")] --> R1["evaluate_repeats()\nchampion"]
    R1 --> AN["analyze_repeats()\nclusters + matched successes"]
    AN -- "EvidencePack\n(untrusted data)" --> PR["Proposer\n(DEV + mutable_files + DEV history)"]

    PR -- "Proposal (edits + prediction)" --> PA["patcher.materialize()\nallowlist + diff + static validate"]
    PA -- "policy / path error" --> RJ1["REJECTED\n(static_gate)"]
    PA -- "SHA snapshot" --> SC["screen()\nfull / staged / hybrid / adaptive"]
    SC -- "eliminated" --> RJ2["screened_out"]
    SC -- "finalists" --> R2["DEV smoke\ndelta > 0 and 0 violations"]
    R2 -- "regression or no gain" --> RJ3["REJECTED\n(dev_smoke)"]

    SEL_D[("SELECTION split\n(disjoint families)")] --> R3["compare_paired()\nchampion vs candidate"]
    R2 -- "passed DEV" --> R3
    R3 --> SG["selection.decide()\n1. hard constraints\n2. 95% family-bootstrap CI > 0"]
    SG -- "insufficient evidence" --> NC["NO_CHANGE\n(champion stays)"]
    SG -- "eligible winner" --> WIN["SELECTED\n(recorded in registry)"]

    SEAL_D[("SEALED split\n(HEL_SEALED_DIR)")] --> SR["sealed_runner.py\n(subprocess, budget 5 queries)"]
    WIN -- "operator CLI only" --> SR
    SR -- "aggregates only\n(per_task=[], regressions redacted)" --> PRB["PR_BODY.md + patch.diff"]
    PRB -- "named --reviewer" --> APP["release approve\ncopies mutable files"]
    APP --> SH["release shadow\nnew vs previous on traffic stream"]
    SH -- "new error / unsafe write / cost breach" --> RB["AUTO-ROLLBACK\nrestore previous SHA"]
    SH -- "clean stream >= min_requests" --> PASS["PASS"]
```

## Runtime verification

`hel/runtime/loop.py` (`AgentRuntime`) can run standalone (`hel demo`, `hel runtime ...`) or inside the main evaluation runner via [runtime_bridge.py](../hel/adapters/runtime_bridge.py) (`adapter: runtime-helpdesk`). Run `python examples/runtime_bridge.py` to inspect a full offline before/after comparison, or `python examples/repair_order.py` to trace a DEV failure through a `checkpoint_fork` repair.

The bridge enforces three separate properties:

1. **Authorization** — an independent default-deny `WriteAuthorizer` inside `GatewayExecutor` checks scope, idempotency key and request authorization *before* dispatching any write to `ToolGateway`, even if the planner erroneously attempts a write.
2. **Execution verification** — `AgentRuntime` checks capability cost budgets on receipts and verifies state changes through a declared read-only gateway tool (`verify_state`) outside planner capabilities, catching HTTP 202 `false_ack` and HTTP 504 `lost_ack` while preserving cassette-pure `event_playback` and `checkpoint_fork`.
3. **Task correctness** — scored externally against final `World` checks by `hel.evaluation.scorers.score_run`.

```mermaid
sequenceDiagram
    participant P as Planner
    participant RT as AgentRuntime (loop.py)
    participant AU as WriteAuthorizer (pre-dispatch)
    participant EX as GatewayExecutor + ToolGateway
    participant W as World (per-run state)
    participant V as Independent Verifier

    loop max_steps (hard step, wall-time and cancel bounds)
        RT->>P: plan(goal, deepcopy(observations))
        P-->>RT: Plan or Action(name, args, idempotency_key, est_cost)
        Note over RT: _admit(): capability registry,<br/>writes require idempotency_key,<br/>cost <= budget, duplicate-key guard
        RT->>EX: execute(deepcopy(action))
        opt Write action
            EX->>AU: authorize(action, goal, scope, grant)
            alt Unauthorized (refusal, read-only, ambiguous, wrong scope)
                AU-->>EX: DENY -> WriteAuthorizationError (0 writes dispatched)
            end
        end
        EX->>W: read or write (may inject HTTP 202 false_ack or 504 lost_ack)
        EX-->>RT: ActionReceipt(action_name, idempotency_key, output, cost)
        Note over RT: Verify receipt matches key and capability budget<br/>and charge cost even on failure
        RT->>V: verify(goal, deepcopy(observations))
        V->>EX: gateway.call("verify_state", operation="runtime.verify")
        EX->>W: Read tables and write history (or replay from cassette)
        alt Matching commit verified in World
            V-->>RT: Verification(passed=True, terminal=True, "Verified ticket")
            Note over RT: RunStatus.VERIFIED
        else HTTP 202 with 0 observed writes
            V-->>RT: Verification(passed=False, terminal=True, "Delivery unverified")
            Note over RT: RunStatus.REJECTED
        else HTTP 504 with 1 observed write
            V-->>RT: Verification(passed=False, terminal=True, "Reconciliation required")
            Note over RT: RunStatus.REJECTED (reconciliation_required=True)
        end
    end
```

## 4. Explicit design scope and trade-offs

| Layer | Implemented in HEL | Intentional boundary / current limitation |
|:--|:--|:--|
| **Execution environment** | Per-run in-memory `World` digital twins (`orders`, `helpdesk`, `tau-retail`) with fault perturbations and checkpoints | No OS/container execution sandbox yet; [tool_sandbox.py](../hel/control/tool_sandbox.py) is a non-executing static admission prototype |
| **Tool interface & replay** | Single `ToolGateway` choke point (`live`, `replay`, `fork`), SHA-pinned capsules, `RuntimeBridge` connecting `AgentRuntime` | Synchronous adapter contract (async SDKs wrap their own loop internally) |
| **Observability** | Deterministic `spans.jsonl`, `cassette.jsonl`, `world.json`, `checkpoint_fork`, static HTML dashboard | Custom JSONL trace format rather than OTLP export |
| **Verification & statistics** | State-based scoring, `analyze_repeats`, family-clustered 95% bootstrap CI (minimum 8 independent families for quality selection), A/A noise calibration (`hel eval noise`) | Multi-round reuse of `SELECTION` is flagged as optimistically biased; only the sealed check is unbiased |
| **Evolution search** | Allowlisted declarative patches, DEV screening (`staged`/`hybrid`/`adaptive`), configurable `--proposer-model` | Incumbent-only parent selection (`operators.py`); exact-SHA experience memory (`experience.py`) rather than multi-branch DGM/HGM archives |
| **Governance & release** | Thread-safe pre-call `SpendLedger`, snapshot-verified `release.py` (unique review lifecycles preserving rollback across rechecks), subprocess `sealed_runner`, label-free `shadow` auto-rollback, DEV/SELECTION-only MCP | Locally `HEL_TRUSTED_RELEASE_RUNNER` (`hel/evaluation/datasets.py`) is a process-level convention against accidental CLI/MCP reads; enforcing isolation against an untrusted caller requires mounting `HEL_SEALED_DIR` only inside a dedicated release CI job |
