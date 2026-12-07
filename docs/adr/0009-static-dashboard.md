# ADR-0009: The dashboard is a static site generated from the artifact store

Status: accepted, 2026-11-17

## Context

Roadmap phase P5 asks for a dashboard, "experiments + traces + diff" first. The
specification suggests Next.js with Tailwind as the target and a simple HTML page as
the start (section 15: "JSON/Markdown reports, CLI and simple HTML first"). ADR-0001
noted that a dashboard might be the point where a database pays off.

What the dashboard has to show already exists as files under `artifacts/`: paired
reports, round decisions, proposals with their predictions and diffs, release records,
the registry log, and per run a span tree, a cassette and (for twin runs) world
checkpoints. Nothing is written concurrently and there is one reader.

Two risks shape the design. Span payloads are untrusted text (model replies, tool
outputs, task wording), so the pages must not execute any of it. And the sealed holdout
must stay sealed: a page must not show what the release flow deliberately kept out of
the shared store.

## Decision

- **`hel dashboard build [--out DIR] [--all-runs]` writes a static site.** One HTML file
  per view (overview, experiments, evolution, releases, registry, runs, flow coverage)
  and per object (experiment, round, run, run pair). The default output is
  `artifacts/dashboard/`. No server, no database, no network: the pages open from
  `file://` and can be zipped and attached to a review.
- **Hand-written templates in Python, no new dependency.** `hel/dashboard/html.py` builds
  markup with `tag()`, which escapes every string child and attribute value unless it is
  explicitly marked `Safe` (markup the module built itself). Untrusted text has no path
  into a page that skips `html.escape`. A template engine would add a dependency for a
  few hundred lines of layout.
- **Defence in depth against script injection.** Each page carries a
  Content-Security-Policy meta tag: `default-src 'none'`, styles inline, and one inline
  script (a table filter) allowed by its SHA-256 hash. A `<script>` that somehow escaped
  escaping would still not run. CSS and JS are inline; nothing is loaded from a CDN.
- **Read-only, and no agent is executed.** The build reads JSON/JSONL only. Flow
  coverage is computed from runs that experiments already recorded, with the adapter's
  declared flow graph; `hel eval coverage` remains the way to produce new runs.
- **Pre-generated pairs instead of a diff server.** A trace page and a diff page are
  written for every task whose outcome changed between baseline and candidate in some
  experiment, for every trace cited as evidence by a round, and for every run outside
  all experiments (single runs, replays, forks). `--all-runs` renders every recorded run
  and every pair. After the demo this is 870 pages, 14 MB, built in about 4 seconds on
  the development machine; `--all-runs` is larger.
- **The sealed split cannot leak through the dashboard.**
  - Paths inside the sealed directory (`HEL_SEALED_DIR`) are never read, wherever it is
    configured, and the build refuses to write into it.
  - An experiment report whose dataset split is `sealed` is skipped, even if one were
    saved into the shared store.
  - Release records are reduced to a fixed list of aggregate fields (rates, delta, CI,
    multipliers, win/loss/tie counts, per-category aggregates) and the *number* of
    critical regressions. Per-task rows and regressed task ids are dropped even if a
    record carried them.
  - A test builds the site with `--all-runs` after a real sealed check and asserts that
    no sealed task id or query appears in any generated file.
- **Recorded verdicts first.** An experiment's gate verdict is the one recorded by its
  round (DEV smoke, SELECTION, winner). Only experiments outside any round (for example
  `hel eval compare`, the cumulative result of an evolution) are judged with the current
  `control/release_gate.yaml`, and the page says so.

## Consequences

- The site is a snapshot. Rebuild it after new runs. A build only replaces a directory
  that an earlier build created (it carries a marker file), so a mistyped `--out` cannot
  delete user files.
- No interactive drill-down beyond links and a row filter. Charts are limited to a
  prediction-calibration scatter and inline bars; the spec's Sankey, Pareto front and
  timelines are not built.
- If the store grows to many thousands of experiments, per-object pages and the full
  runs list will become slow to build and heavy to browse. That, or several concurrent
  writers, is the point at which ADR-0001's database becomes worthwhile; the typed
  models stay the schema.
- Writing the sealed-leak test exposed a dataset issue: `search-v1` and `search-v2`
  split the same task families differently. 55 of the 61 `search-v1` SEALED tasks (18
  families) are public tasks in `search-v2` DEV or SELECTION, and 54 of the 87
  `search-v2` SEALED tasks are public in `search-v1` DEV or SELECTION, with the same ids
  and queries. A string that is public in the repository is not a secret the dashboard
  can leak, so the test checks only sealed items that are not public in any dataset. The
  holdouts themselves are weaker than they look: evolving on one dataset shows the
  proposer DEV evidence from families that are the other dataset's holdout. Left for a
  separate change.
