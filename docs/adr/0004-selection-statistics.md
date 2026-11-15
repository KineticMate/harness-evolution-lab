# ADR-0004: Strict success, family-level bootstrap, constraints before utility

Status: accepted, 2026-11-15

## Context

A single `new_score > old_score` comparison promotes noise. Tasks inside a family are
paraphrases of one intent, so they are not independent samples.

## Decision

- Headline metric: strict success per task (recall over gold groups meets the task
  threshold, no forbidden item returned, run finished cleanly). Recall@5 and MRR@5
  are reported alongside.
- Uncertainty: paired cluster bootstrap over task families, 4000 resamples, fixed
  seed, percentile 95% interval.
- Order of decisions: hard constraints first (run errors, critical-task regressions,
  cost and p95 caps, per-category regression budget), then evidence (minimum uplift
  and CI lower bound above zero). Anything else is `NO_CHANGE`.
- A candidate must improve DEV before SELECTION budget is spent on it.

## Consequences

- With few families the interval is wide and the system declines to act. With 12
  SELECTION families a real +16.7 pp improvement was not selected; the benchmark was
  enlarged to 25 families instead of loosening the gate.
- SELECTION is reused across rounds and therefore overfits over time. Evolution
  reports label the cumulative number as biased; only the sealed check is unbiased.
- Thresholds in `control/release_gate.yaml` are starting points, not standards.
