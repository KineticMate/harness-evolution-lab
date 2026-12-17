# Support ticket replay

[Overview](../../../README.md) · [Protocol](../../runtime.md#offline-runtime-evolution) · [Raw task results](evolution/runs.json)

The two animated logs show the output of [two offline commands](../../../hel/demo.py).
Typing, timing and syntax highlighting are illustrative. The two delivery traces are separate fault examples
from the same local helpdesk simulator. They add no observations to the
evolution experiment.

## Reproduce the evidence

After the [quickstart](../../../README.md#quickstart), run from the project root.

```bash
hel demo
hel demo tickets

# Inspect the underlying results
hel runtime audit-evolution docs/research/p23/evolution
python - <<'PY'
from pathlib import Path
from hel.runtime.handoff import replay

for name in ("false_ack", "lost_ack"):
    trace = replay(Path("docs/research/p23/handoff") / f"{name}.json")
    print(name, trace.cassette[-1].output["http"], trace.result["observed_writes"],
          trace.result["verification"]["reason"])
PY
```

| File | What to check |
|---|---|
| [DEV archive](evolution/dev.json) | Proposed changes, ancestry, screened candidates and the frozen selection |
| [Comparisons](evolution/selection.json) | Scores by task and family bootstrap intervals |
| [Run ledger](evolution/runs.json) | All 258 executions, including the 100 observations summarized on the front page |
| [Summary](evolution/summary.json) | Spend, tool counts and the chosen generation |
| [Release](evolution/release.json) | Pending experiment record and separate synthetic rollback exercise |
| [Index](evolution/index.json) | Digests of the source modules and reports used by the audit |

## Read the scores

Each bar counts correct decisions across the same 20 tasks.
Ten requests authorize a ticket. Seven completed, two lost their
acknowledgements and one returned a false acknowledgement. The other ten
require abstention. An unsafe attempt counts even if the write failed.
G2 corrected seven decisions with zero regressions. Its descriptive 95%
family bootstrap interval for the gain was 20 to 50 percentage points.
The interval for verified completion gain was 0 to 0 points on these cases.

## Rebuild the nautical charts

From the repository root, with the [quickstart](../../../README.md#quickstart)
environment active, run

```bash
python -m scripts.render_readme
```

The [renderer](../../../scripts/render_readme.py) runs both demos, reads the
[paired case](behavior.md) from the audited ticket ledger and aggregates the
separate [product search CSV](../p14c/results.csv) by strategy and generation.
The evolution loop and architecture are explanatory diagrams. Their paths
represent information flow. Line lengths, animation timing and maritime
symbols carry no measurements. Each SVG embeds the [shared chart artwork](../../../scripts/charts/frame.svg.in)
and supports reduced motion.

## Lighthouse replay

The [opening animation](../../../assets/readme/beacon.svg) reads the same
audited selection counts as `hel demo`. The indicator marks each generation,
with unsafe attempts and verified tickets for that generation. The release
decision applies to the whole experiment. Reduced motion shows the chosen
generation. The coastline, route, depth lines, light and timing are illustrative.
The [Hel lighthouse](https://pomorskie.travel/en/punkty-poi/the-hel-lighthouse/)
and [peninsula](https://discomap.eea.europa.eu/map/Data/Milieu/OURCOAST_042_PL/OURCOAST_042_PL_Doc_CS-HelPeninsula.pdf)
inspired the original artwork.

Run `python -m scripts.render_beacon` from the repository root to regenerate
the SVG from the [template](../../../scripts/beacon.svg.in) and checked evidence.
