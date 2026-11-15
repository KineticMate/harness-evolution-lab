# Agent Bootstrap Prompt — Harness Evolution Lab

Build an **eval-driven, replayable, framework-agnostic agent harness improvement platform** based on `../Harness_Evolution_Lab_MASTER_SPEC.md`.

## First milestone

Deliver a real vertical slice: `SearchHarnessAdapter` → trace recorder → immutable harness SHA → ReplayCapsule/tool cassette → deterministic scorer → paired baseline-vs-challenger evaluation → structured report.

## Mandatory design rules

1. Separation of Execution / Observation / Evaluation / Evolution / Control.
2. Mutation allowlists enforced by code and file permissions, not merely prompting.
3. Independent protected holdout never mounted into untrusted optimizer jobs.
4. No production credentials in candidate execution, replay, tests or pull requests.
5. All changes represented by Git diffs linked to trace evidence and predictions.
6. `NO_CHANGE` outcome allowed; no automatic production deployment.
7. Quality metrics, costs, test coverage and uncertainties reported honestly.
8. Every phase: tests, runnable CLI demo, README and an architecture decision note.

## Suggested order

1. `uv`, Pydantic, pytest, Ruff, typed protocols.
2. Small synthetic search corpus and golden tasks.
3. Trace IDs, spans, cassette, state snapshot.
4. Paired scoring and CSV/Markdown report.
5. Failure evidence and constrained proposal schema.
6. Candidate worktrees, sandbox, selection and `NO_CHANGE`.
7. Only then stateful digital twin, CI/CD release gates and second agent adapter.

Do not build the frontend until the full P0–P2 engine has passing tests.
