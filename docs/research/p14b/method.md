# P14.2b · Independent offline search protocol

Frozen on 2026-12-16 before training. The reviewed implementation digest is
`1f6a10880625df559754f4a172f2ada1584d4f3cf3dae1c967dbc3943317300e`.
This is a new experiment. The P14.2 compatibility check and its receipts remain intact.

## Question

With the same starting search harness, finite action vocabulary and budget,
how well do the independently selected G5 configurations generalize to new
public questions? The primary outcome is strict success on the new
challenge, averaged over families and then five seeds. The secondary
measurements are G0–G5 trajectories, cost units, category changes and
protected regressions. Use paired family bootstrap intervals for G5
differences with 10,000 resamples and seed 1729. Average across seeds within
a family first. These intervals describe family uncertainty conditional on
the five seeds. They do not model deployment or all possible random runs.
Report any losses. Do not select a generation based on challenge results.

## Conditions

* Seeds 11, 29, 47, 71 and 97. One independent controller process and store
  per engine and seed. Each starts at search-agent-v0.1.0, evaluates its
  baseline and creates three fresh configurations in each of five generations.
  Every new configuration is evaluated on all 117 search-v1 DEV tasks exactly
  once. Identical full execution budgets are charged even for partial feedback.
  Simulated catalog costs and results may differ. The overall ceiling is
  1,800 seconds and USD 0. No external model, selection split, sealed query,
  promotion, deployment or release-gate change is allowed.
* Each choice edits one legal policy using the shared action vocabulary.
  It includes filtering, routing, diversification, fallback, expansion,
  field weighting and BM25 settings. The vocabulary expansion table is mined
  independently once from each run's G0 DEV diagnostics and kept fixed.
  Controllers may select that edit and tune its weight. Later partial scores
  cannot leak into subsequent action definitions. Check candidates through
  the HEL patcher and reject duplicate policy contents within a run.
* HEL selects the incumbent and uses the native heuristic proposer and
  predicted-effect ranking on that parent's current DEV diagnostic pack.
  Mechanisms map to the common edit definitions. Fill remaining slots by
  seeded exploration. Keep a strict improvement in mean family success.
* GEAR uses upstream Python GEPA at 8759626 with its frontier parent selector
  restricted to scopes with failures, local/bridge/global sampling, ranking
  and promotion. A local rule-based planner prioritizes actions from observed
  failure counts by category, then fills remaining slots in seeded order.
  Only requested task scores enter GEAR's evidence. Its global ranker picks
  the incumbent from fully observed profiles. There is no constant score.
* Random Search is a uniform random mutation control with best-so-far
  retention. It samples three legal actions without replacement from its
  current parent. It uses no diagnostics to propose actions.
* These are three local strategies over a shared policy language. HEL and
  GEAR use different diagnosis policies. Neither system generates free-form
  code or prompts. The comparison covers these configured strategies and
  does not measure native cloud products or unconstrained optimizers.

## Separation and validation

The controller receives a restricted, read-only staged source tree in a
macOS sandbox. The host owns the deterministic executor, scorer and validated
stores. G0 checks require identical rankings. Later arms can differ freely.
Abort on missing receipts, invalid actions, unpaired budgets or runtime errors.
Keep failed attempts. After all controllers exit, lock all 90 checkpoint
identities before scoring any on the 50 external queries. The new synthetic
challenge has 25 families with two paraphrases each and uses the same catalog.
It checks disjoint query strings, family IDs and exact gold-group/forbidden
signatures relative to training. Topics and products can overlap. It is
public, locally authored and has not been independently human-labelled.
No external results can enter search. The external G0–G5 curves are descriptive.

Reproduce on the same macOS checkout with P14_GEAR_ROOT pointing at the
pinned local upstream checkout. Use a new directory for a separate study.

```bash
.venv/bin/python -Bm scripts.run_p14b --gear "$P14_GEAR_ROOT" --freeze
.venv/bin/python -Bm scripts.run_p14b --gear "$P14_GEAR_ROOT" --run-sha "$REVIEWED_SHA" --out "$NEW_OUTPUT"
```
