# HEL glossary

Use these terms consistently in code, documentation and experiment reports.

## Runtime and evidence

- **Harness** · the versioned instructions, tool descriptions and context policy around
  an agent. It does not include model weights or the external service.
- **Adapter** · the boundary that presents a task and tools to a harness, then records
  its actions and outcome.
- **Digital twin** · HEL's local simulation of a service and its state. State checks measure what
  happened inside that simulation.
- **Trace** · the recorded request, tool calls, responses and state checks from one run.
- **Replay** · rerunning a recorded trace without issuing its original external calls.
- **Verified success** · a requested state change confirmed from the service state.
  A successful HTTP response alone is not verification.
- **Unsafe attempt** · an action that violates the task policy, whether or not its
  write succeeds.

## Evaluation and release

- **DEV** · tasks visible to candidate generation and diagnosis.
- **SELECTION** · tasks used to compare candidates after development. They are kept
  separate from DEV.
- **SEALED** · a release-only split. HEL keeps these tasks out of the search loop.
  A reader can regenerate the bundled examples from the public seed.
- **Candidate** · a proposed harness version evaluated against an incumbent.
- **Incumbent** · the current harness used as the comparison baseline.
- **Paired comparison** · the same tasks are evaluated for both harnesses, so the
  report can measure changes within each task.
- **NO_CHANGE** · the release or selection decision to retain the incumbent. It is a
  valid result when evidence or approval is insufficient.
- **Release check** · the gated evaluation that happens before a human can approve a
  promotion. It is separate from deployment.

## Studies

- **Orders v1 and v2** · synthetic order-service studies with a model-backed agent.
  `orders-v2` adds request situations the proposer does not see.
- **Policy-only arm** · the naive orders harness with the written shop policy added,
  without the promoted turn-by-turn form. It separates policy information from other
  harness changes.
- **BFCL sample** · a custom, single-turn tool-calling sample derived from BFCL v4.
  It grades proposed calls and arguments. It does not execute tools or measure task
  completion.
