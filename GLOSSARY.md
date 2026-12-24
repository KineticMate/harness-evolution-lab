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

## Checking your own agent

- **Check** · one paired comparison of the old and the new version of a user's own agent,
  ending in a verdict. It judges a finished edit. It does not search for edits, approve a
  promotion or deploy. It is separate from the release check.
- **Old version** · the agent as it stood before the edit under check. By default, the last commit.
  It can also be another commit, the commit where the current work left a branch, or the current
  files with one file in an older version.
- **New version** · the agent with the edit under check. Always the current files.
- **Entry file** · the file that the agent command starts. It always counts as a part of the agent.
- **Verdict** · the result of a check: `BETTER`, `WORSE` or `NOT ENOUGH EVIDENCE`. The first
  two require the whole uncertainty interval on one side of zero.
- **Critical rule** · a rule that must never be broken. The user's own scorer script names each
  one that a run broke. If the new version breaks it in more runs than the old one, `BETTER` is
  ruled out. A clear increase means `WORSE`, whatever the average gain.
- **Scorer** · what decides whether one answer is correct: an expected value written in the
  task, or the user's own script. The current script judges the runs of both versions. It can also
  inspect the state left behind and report a broken critical rule.
- **Missing grade** · the user's own scorer script says that it cannot tell whether an answer is
  correct, for example because nobody has judged it yet. The answer counts neither as correct nor
  as wrong. If both versions gave the same answer, compared as JSON values, and neither has a grade,
  the two runs count as equal. Otherwise their difference is unknown.
- **Reset** · the user's own command that restores the state outside the project before every run
  of either version.
- **Service failure** · a run the agent reports as impossible because a service it depends on
  was unavailable. Any other crash or timeout is a failed run of that version.
- **Cost report** · what the agent says one run cost, next to its answer. A run without one counts
  as the most expensive run so far. Until a run has reported a cost, the declared cost counts, or
  the highest one of the newest saved check.
- **Cost limit** · the most that all runs of one check may cost together. HEL starts no run that
  could pass it. A check that reaches it ends without a verdict.
- **Response time** · the time from the start of the agent command to its end, without copies,
  reset and scoring.
- **Warning** · what the user should know next to the verdict, such as a higher cost or a drop in
  one category of tasks. It never changes the verdict.
- **Task group** · tasks that are variants of one situation. A group counts once towards the
  minimum for a verdict. Tasks without a group that have the same input form one group. Any other
  task without a group is its own group.

## Studies

- **Orders v1 and v2** · synthetic order-service studies with a model-backed agent.
  `orders-v2` adds request situations the proposer does not see.
- **Policy-only arm** · the naive orders harness with the written shop policy added,
  without the promoted turn-by-turn form. It separates policy information from other
  harness changes.
- **BFCL sample** · a custom, single-turn tool-calling sample derived from BFCL v4.
  It grades proposed calls and arguments. It does not execute tools or measure task
  completion.
