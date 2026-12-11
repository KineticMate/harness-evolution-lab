# ADR-0016: Adapter for build tasks in an external lab (`artifact-lab`)

Status: accepted for the replay path, 2026-12-11. The live builder, the blind review
stage and the "not worse and cheaper" gate path are not built.

## Context

Every agent in this repository runs on a benchmark that was written for it. The open
question in the README ("a harness improvement that is more than information") needs a
task that someone else defined and a scorer that this repository does not own.

Such a system exists outside the repository: a private design lab in which a coding
agent (the *builder*) rebuilds a target picture of a print product as an editable SVG,
one file per side. The lab has its own task files, its own command-line check (print
gates, text placement, image similarity) and recorded builds with their cost. The goal
there is cost: the same quality for a fraction of the spend.

Three facts from that lab shaped this decision. They were measured on its recorded
builds, with no model call:

- The lab's check is deterministic: every side gave the same result twice.
- The check does not rank builds the way a blind reviewer does. On the one task with
  several reviewed builds, the count of correctly placed text lines had no positive
  rank correlation with the review score.
- A blind review of one build costs about as much as the build.

## Decision

- **HEL does not import the lab.** The adapter reads files under `HEL_ARTIFACT_LAB`
  and calls the lab's own CLI. The contract (task files, recorded results, `prepare`,
  `check`) is written in `hel/adapters/artifact_lab/lab.py`. The lab keeps its code,
  its tasks and its scorer; this repository holds no lab content.
- **A study lives in its own lab root.** Harnesses, the dataset and the gate for a
  private lab sit in a separate `HEL_ROOT`, outside this repository.
- **A build task has sides.** `Task.artifact` lists the sides to deliver. A task with
  `artifact` is scored from the lab's measurement (profile `artifact_gates_v1`):
  `success` is "every side delivered and through the lab's gates", `recall` is the
  share of text lines in place.
- **`success` here is a smoke gate, not acceptance.** It says the build is valid. It
  does not say the build is good, because the lab's check does not track the blind
  review. A comparison on this adapter can show that a candidate is cheaper and still
  valid; it cannot show that the candidate is not worse. That needs the review stage.
- **Builder and measurement are tools.** `builder` makes the files and carries the
  cost (cost units are USD, latency is build time). `measure` copies the build into a
  fresh run directory that the lab's `prepare` made from the task, and runs `check`
  there. A build cannot replace the picture it is compared with, and a path that
  leaves the lab is refused. Both calls are in the cassette, so a run replays without
  the lab.
- **The first builder is `recorded`.** `policies/builder.yaml` maps a task to a build
  that already exists in the lab's `results/`. The pipeline then runs on real builds
  and real recorded cost with no spend. The adapter is deterministic only because it
  replays one recorded sample of a stochastic builder.
- **The split is a person's decision.** `hel dataset lab --spec FILE` builds the
  dataset from a split file that names every task, its split and its family. The
  catalog keeps a hash of each task file and picture; a task that changes afterwards
  is refused at run time.

## Consequences

- Tests use a stand-in lab (`tests/fixtures/fake_lab/lab`, a 40-line CLI) and files
  made in a temporary directory. No test needs the real lab, a renderer or a model.
- On the private lab, every replayed build matched the lab's own check side by side,
  and the cost HEL reports equals the recorded agent and asset spend.
- `hel eval run` and `hel eval compare` work on build tasks. `hel evolve` does not:
  there is no proposer for this adapter.

## Not built

- **Live builder.** It will be a separate, stochastic adapter (`repeats` above 1, a
  spend cap on every call), so that the replay adapter stays free and deterministic.
- **Blind review stage.** Pairwise, against the champion's build of the same task,
  with the reviewer's own noise measured first.
- **Gate path "not worse and cheaper".** The release gate promotes on a success gain.
  A cost study needs a non-inferiority margin on quality and a required cost ratio,
  both written down before the run. This is an owner decision, not a relaxation of
  the existing thresholds.
- **Builder noise.** Each task has one recorded build, so run-to-run variance of cost
  and quality is unknown until an A/A run.
