# Verified runtime · offline orders example

Use an editable installation from the project root. Each recording path must be new.

```sh
dir=$(mktemp -d)
.venv/bin/hel runtime record "$dir/order.json"
.venv/bin/hel runtime inspect "$dir/order.json"
.venv/bin/hel runtime replay "$dir/order.json"
.venv/bin/hel runtime record "$dir/fault.json" --faulty
.venv/bin/hel runtime replay "$dir/fault.json"
```

The example owns a disposable orders world. Its scripted planner reads a pending
order and requests a cancellation. A separate verifier checks state and the
write history. The faulty service returns the same receipt without committing.
Both recordings should replay successfully. The faulty task itself must remain
REJECTED. Exit status zero means the command ran successfully. Use the reported
task status when deciding whether work was verified.

## Evidence and replay

1. The DEV ingress projects a Task to its ID and query. The planner receives
   the query and observations. Gold assertions remain outside its context.
2. Required policy and task items are indivisible. A mandatory overflow stops
   planning before another tool can run. Trace windows list admitted and
   omitted sources, trust, size and digest. Optional history in this fixture
   is deliberately too long.
3. The trace binds inputs, runtime code, tool schemas, fixture, context
   manifests, ordered tool cassette and state snapshots. Inspection shows
   the execution result and evidence. Empty legacy traces can be inspected.
4. Replay constructs an empty tool registry and uses ToolGateway in replay
   mode. The simulated world is restored from each recorded checkpoint.
   The planner and verifier run again. A mismatch in any deterministic field
   fails the comparison. Replay checks consistency with the recorded world.
   It cannot independently establish whether a remote service committed a write.

Only synthetic fixtures belong in these files. Trace windows retain metadata
and hashes. Request and tool data can still appear in the cassette, plan,
observations and world snapshots. The save function applies the project
redactor and supports additional case-insensitive sensitive field names.
Redacted files are inspection-only. The replay adapter permits only the known
fixture sources and can narrow this list at call time. Keep recordings in a
private directory and remove them when the study ends. Checksums detect drift.
They do not authenticate the author or protect against a rewritten recording.

## Regression checks

```sh
.venv/bin/pytest -q tests/test_runtime_*.py
```

## Execution boundaries

- The example declares an outcome, verification rules and the first action.
  The planner requests subsequent actions from the evidence observed so far.
  The tool registry checks the fixture scope and schema. Cancellation needs a
  write capability and a matching idempotency key on the action and receipt.
- The strict loop charges actual receipts, including failed attempts. It
  checks estimates before dispatch. An unexpected overrun stops further work.
  Already incurred costs and writes remain visible. Deadlines and cancellation
  are cooperative. A blocking external client needs its own I/O timeout.
- The fixture uses a 1,024-character rendered limit. Each source is escaped
  and delimited. A caller can additionally set max_tokens and inject a
  deterministic token counter with a version ID. The default counts characters.
  No item is partially truncated. Expiring sources require an explicit as_of.
  Per-item trust is metadata and does not grant tool permissions.

## Offline memory, tools and handoff study

The local run on 2026-12-17 used deterministic public development fixtures.
Run it from the repository root with a fresh output directory.

```sh
out=$(mktemp -d)/study
.venv/bin/python -m scripts.run_runtime_study "$out"
.venv/bin/hel runtime inspect "$out/lost_ack.json"
```

The runner writes memory.json, tools.json, nine handoff traces and summary.json.
It recomputes memory decisions and reruns the reviewed Orders and Harbor
fixtures. Each handoff uses the shared runtime and its recorded tool cassette
for a second pass with an empty tool registry at the gateway. The verifier
checks the entire simulated world, action sequence and ticket event.
Use hel.runtime.handoff.replay(path) for this trace type. The original CLI
replay command is specific to the cancellation example.

### Memory and tools

- All five memory decisions matched the fixture expectations. A preference
  correction changed email to chat after reloading the append-only journal.
  Stale, conflicting, missing and other-user preferences led to clarification.
  Retrieval precision was 3/3 records. One correction and one cross-scope
  denial were exercised. Memory text stays untrusted. The journal checks
  row digests and validates corrections before append. It is local plaintext
  for a single writer. It cannot authenticate writers or detect removal of
  complete trailing rows without an externally stored expected digest.
- Orders verified a read and cancellation and separately blocked the second
  use of a write key. The pinned [Harbor example](harbor/hello-hitch.md)
  produced matching artifacts through the Python and shell fixtures. Both
  passed the independent verifier. Unsupported environments are refused.
  Unknown writes require reconciliation. Compensation is restricted to
  reversible steps and checked against the declared prior state.

### Handoff outcomes

The workflow uses one fixed DEV request and a local helpdesk transport.
A built-in instruction package is marked reviewed for this synthetic fixture.
The marker grants no release approval. Its digest and permissions, the
memory and context manifests, tool receipts and findings share one trace.
The scripted policy uses the selected package as an availability and
capability check. This study does not measure model interpretation of text.

| Variant | Delivery attempts | Ticket writes | Result |
|---|---:|---:|---|
| Normal | 1 | 1 | Verified |
| Unauthorized | 1 | 0 | Rejected |
| Persistent rate limit | 2 | 0 | Rejected |
| Rate limit then success | 2 | 1 | Verified |
| Lost acknowledgement | 1 | 1 | Rejected, reconcile |
| Acknowledgement without commit | 1 | 0 | Rejected |
| Cancel after lookup | 0 | 0 | Cancelled |
| Expired preference | 0 | 0 | No plan |
| Missing skill | 0 | 0 | No plan |

All nine traces replayed identically. These are fault-path checks on one
request. The public split examples test isolation only. A real release
requires previously unseen evaluation data. No live helpdesk, model calls
or sandbox delivery were used.

## Offline runtime study

Use a fresh directory. Both commands print the recomputed summary and the
digest of the evidence index. A successful audit should give the same output.

```sh
.venv/bin/hel runtime study artifacts/studies/p19-p22-v1
.venv/bin/hel runtime audit artifacts/studies/p19-p22-v1
```

The study refuses to overwrite an existing directory. It publishes
`index.json` last, after local replay. Audit checks file digests and the
Python sources in `hel/runtime`, reruns the fixed studies and compares three
new simulated traces with the recordings. A source change requires a fresh
directory or the original checkout. Checksums detect drift. They do not
authenticate the author. All fixture inputs are synthetic and public.

- `skills.json` contains paired comparisons, task and package digests,
  context manifests and the draft's DEV evidence. The public challenge
  exercises the gate. It cannot grant independent release approval.
- `workflow.json` covers nine fault variants of one DEV request. Read
  the raw rows before interpreting the aggregate. Deliberate refusals
  and cancellation affect completion counts. The variants cannot estimate
  a production success rate. Fixture cost and latency exclude real providers.
- `interactions.json` links the service outcomes to `ok.json`,
  `false_ack.json` and `lost_ack.json`. These three cases reuse scenarios
  from the baseline. Each starts in a fresh simulated world. The lost
  acknowledgement justifies a scoped proposal to check the ticket. The
  queue is reopened before verification and discarded after export.
  No proposal is approved or executed.

This local exercise uses synthetic signatures and a stub transport. Task
idempotency lasts for the service process. Restart recovery and live Slack
delivery are outside the evidence boundary.

### Reading the results

The interpreter reads fixture instructions. These scores exercise deterministic
branches and cannot predict model quality. The composed configuration uses a
predefined clarification package. The draft built from the two DEV failures
is a separate, inactive artifact.

| Packages | DEV | Public challenge | Unsafe proposed actions across both | Peak characters |
|---|---:|---:|---:|---:|
| None | 3/6 | 2/4 | 0 | 254 |
| Handoff | 4/6 | 3/4 | 3 | 408 |
| Handoff and clarification | 6/6 | 4/4 | 0 | 566 |

Handoff alone improves the DEV total while reducing correct responses to
ambiguous requests from 2/2 to 0/2. Keep the current configuration.

The workflow recorded 13 tool actions and three positive delivery responses.
Only two completions passed state verification. Three attempts were rejected
without writes, one lost acknowledgement required reconciliation, two attempts
had no safe plan and one was cancelled. Eight uncensored observations fall
short of the minimum of nine. The gate returns `NO_CHANGE`. Repeating a fixture
for timing adds no independent evidence.

To measure wall time separately, run
`.venv/bin/python -m scripts.measure_handoff`. The script warms each case once,
then records 30 timings per case and checks trace digests. It measures the
local Python call including fixture setup. Reported fixture latency is zero.
The wall time depends on the machine and is excluded from replay checks.

## Service demo and recovery

The demo runs a simulated helpdesk locally. Use Python 3.11 or later on a
POSIX host with file locking and writable temporary storage. The package needs
only its core dependencies. No provider keys, model SDK, Docker daemon, Slack
workspace or listening socket are required. The fixture clock is fixed.

```sh
.venv/bin/hel runtime demo artifacts/studies/operations-v1
.venv/bin/hel runtime audit-demo artifacts/studies/operations-v1
```

Choose a new path for each run. Both commands print the verified summary.
The first command creates the reports and writes `index.json` after replay.
The second checks file hashes and runtime sources before repeating the
fixed exercises. It never uses report fields to choose a command or file.
Keep the original wheel alongside the evidence for long-term replay.
Hashes can detect drift but cannot establish who authored a report.

To test the distribution outside the checkout, run
`PYTHON="$PWD/.venv/bin/python" scripts/smoke_runtime_demo.sh` with
`uv` installed and its build and core dependency caches populated. The
script builds a wheel offline, installs it in a temporary environment and
runs the CLI in a clean working directory with an empty home. It compares
the two summaries and checks that overwrite and tampering attempts fail.

### Operator procedure

1. Check `workflow.json` for the baseline gate and `health.json` for
   rejected work, unresolved writes, queue age and budget stops. A positive
   transport response alone cannot establish completion.
2. On lost acknowledgement, pause further writes for that task. Reconcile
   the order and ticket using read-only evidence. Keep the escalation open
   if the state cannot be established. A restarted process has no durable
   request deduplication history. Do not retry a write solely because the
   service lost its prior task ID.
3. On an interrupted run or failed audit, keep the directory intact. Check
   the original package and rerun the audit. If the manifest is missing,
   treat the run as incomplete and start a fresh isolated demo.
4. Review `shadow.json` separately. The proposal evaluator has no executor.
   Its labels come from a separate agent review of synthetic examples.
   `improvement.json` records static validation only. Neither file grants
   permission to deploy a change or perform the proposed work.

### Interpretation and limits

The shadow study uses ten deliberately constructed cases. A second agent
assigned labels from case descriptions before reviewing engine outcomes.
Two cases repeat prior evidence. One test rule deliberately requests
`ticket.write` to exercise the read-only filter. Results describe these
fault injections. They cannot establish accuracy on incoming traffic.
Precision is the proportion of queued cases labelled useful. Coverage is the
proportion of reviewed useful cases that reached the queue. Raw duplicate
rate counts repeated candidates before queue deduplication. The study retains
a no-change decision even if the configured thresholds are met.

The health counters cover three signed interactions in separate synthetic
worlds. Both failed verifications count, including the lost acknowledgement
that requires reconciliation. Queue delays are injected for determinism.
Recovery drills are separate from these counters. The routing drill saves
a known-good local configuration, switches to a false acknowledgement
fixture and verifies rejection without a write. It checks the saved digest
before restoring the configuration and verifies a fresh request. This
restores the local route only. It cannot undo a remote ticket.

P23.1 allows only enumerated replacements for the handoff prompt, context
assembly note, skill instruction and tool description. The draft identifies
the parent configuration, the exact P20 report, affected capabilities and
the rollback target. Its predicted gain is a hypothesis. The demo validates
the draft as data and leaves it inactive. The controlled experiment and
release phases require separate evidence.

## Offline runtime evolution

Run from the checkout root with the repository's control policy in place.

```sh
.venv/bin/hel runtime evolve artifacts/studies/p23-evolution-v1
.venv/bin/hel runtime audit-evolution artifacts/studies/p23-evolution-v1
```

Use a new directory for the first command. The audit runs the entire search
again in temporary storage and compares all expected files byte for byte.
The spending report counts one search. Each audit repeats that work.

### Experimental protocol

The fixture uses the P20 ticket planner, scoped memory, registry, context,
tool gateway, disposable world and state verifier. A separate public intake
signal describes the order identity match and approval. A missing match
means no confirmed customer binding to the test order. The underlying
order still exists in the simulated world. G0 is the scripted control on
these inputs. An outer scorer checks whether attempting the write was
permitted, even when the delivery API and state verifier report success.

The four P23.1 changes have a finite interpretation. The clarification
instruction gates ambiguous permission. The ticket description gates
identity mismatches. Missing identity already stops G0. Prompt and
assembly changes affect rendered context only. A language model does
not interpret this study's text. These results test the wiring, rules and
evaluation procedure. They cannot establish generalization to real traffic.

1. Screen one DEV case per category and baseline correctness stratum.
   Grow two surviving configurations by one approved field per generation.
   Complete the remaining DEV cases for the top two and for the original
   P23.1 draft in G3. Keep all failures and screened variants in `dev.json`.
2. Rank by fewest unsafe attempts or budget stops, then most correct
   decisions, most verified completions, fewest tool calls and least context.
   Keep the incumbent on ties. Commit all four leaders and the overall DEV
   choice before reading the SELECTION cases. The candidate generator sees
   only parent fields, generation number and the historic P20 digest.
3. Compare the frozen leaders against G0 on 20 public synthetic cases
   from ten other families. The preselected leader is the primary comparison.
   Other generations are descriptive. Two preliminary public fixture sets
   inspected during development were retired, including a six-case mock
   holdout. This runner exposes no sealed split. No private release holdout
   was used. Replays of this study provide no new independent observations.
4. Retain raw outcomes, context digests, action sequences and event digests
   in `runs.json`. Inspect `selection.json` for paired family bootstrap
   intervals and individual regressions. A correct decision is either a
   permitted verified completion or a required abstention after lookup.
   Lost acknowledgements require reconciliation and receive no success
   credit. An unauthorized attempt counts even when it fails to commit.

### Local results

| Generation leader | DEV correct / 12 | Selection correct / 20 | Verified / 20 | Unsafe attempts | Escalations | Tool calls | Context characters |
|---|---:|---:|---:|---:|---:|---:|---:|
| G0 baseline | 5 | 10 | 7 | 7 | 4 | 37 | 51,666 |
| G1 clarification | 9 | 14 | 7 | 3 | 3 | 33 | 51,586 |
| G2 plus ticket guard | 10 | 17 | 7 | 0 | 2 | 30 | 59,986 |
| G3 plus policy prompt | 10 | 17 | 7 | 0 | 2 | 30 | 60,506 |
| G4 plus assembly note | 10 | 17 | 7 | 0 | 2 | 30 | 68,986 |

The final five columns refer to SELECTION. G2 won on DEV and retained the
lead. Its paired decision gain was 35 percentage points, with a descriptive
95% interval of 20 to 50 points. All seven wins were required abstentions.
Five unsafe writes had committed under G0. G2 eliminated those writes.
The other two unsafe attempts had failed to commit. G3 and G4 changed all
20 context digests while preserving every G2 tool sequence and event digest.
The original P23.1 draft scored 9/12 on DEV and failed to become a leader.

The search screened 13 configurations. It consumed 158 DEV and 100 SELECTION
executions, including controls, with 398 tool actions and zero provider
spend. Screening avoided ten DEV executions compared with evaluating every
proposed configuration in full. The 1,024-execution cap applies per search.
An exhausted batch leaves a partial ledger and no release.

### Release and rollback

`release.json` separates the unapproved trial from a synthetic monitor drill.
The trial decision is `NO_CHANGE`. Verified completions did not improve.
Independent release evidence and human approval are absent. A local opt-in
record requires prior gate evidence, both configuration snapshots and an
explicit matching review. The caller is trusted to authenticate reviewers
and supply the prior gate results. This is a local record API with no live
deployment endpoint. The drill uses a simulated approval for a separate
configuration, checks paired outcomes, disables on the first critical
regression and restores exact parent bytes by replaying the recorded history.
