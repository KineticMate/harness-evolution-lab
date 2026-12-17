"""Generate the README sea chart from audited offline generation leaders."""

from html import escape
from math import atan2, degrees
from pathlib import Path
from string import Template

from hel.evolution.runtime_search import audit

ROOT = Path(__file__).resolve().parents[1]
# Schematic positions and arrival times (% of playback), not measurements.
STOPS = [(110, 329, 0), (328, 390, 17), (542, 300, 35), (750, 350, 53), (982, 326, 71)]
DURATION = 16


def build() -> str:
    result = audit(ROOT / "docs/research/p23/evolution")
    rows = result["generations"]
    if [g["generation"] for g in rows] != list(range(len(STOPS))):
        raise ValueError("Update the chart layout for the new generation count")
    waypoints, route, stages, motion = [], [], [], []
    fallback = ""
    angle = 0.0
    for i, ((x, y, start), row) in enumerate(zip(STOPS, rows, strict=True)):
        m = row["selection"]
        hits, total = m["correct_count"], m["run_count"]
        unsafe = m["unsafe_count"]
        tint = "#ffac87" if unsafe else "#76e5bf"
        label = y + 49 if i == 4 else y - (45 if i == 1 else 29)
        waypoints.append(f"""<circle cx="{x}" cy="{y}" r="8" fill="#09252f"
 stroke="{tint}" stroke-width="3"/>
<text x="{x}" y="{label}" text-anchor="middle" fill="{tint}"
 style="font-weight:bold;font-size:23px;fill:{tint}">G{i} · {hits}/{total}</text>""")
        pos = f"translate({x}px,{y}px)"
        end = 100
        if i:
            motion.append(f"{start}%,{start + 4}%{{transform:{pos} rotate({angle}deg)}}")
        if i + 1 < len(STOPS):
            nx, ny, end = STOPS[i + 1]
            angle = round(degrees(atan2(ny - y, nx - x)), 1)
            route.append(
                f'<path d="M{x} {y}L{nx} {ny}" stroke="{tint}" '
                'stroke-width="3" stroke-dasharray="7 7"/>'
            )
            motion.append(
                f"{'0%,' if not i else ''}{start + 6}%{{transform:{pos} rotate({angle}deg)}}"
            )
        else:
            motion.append(f"98%,100%{{transform:{pos} rotate({angle}deg)}}")
        stats = f"""<text x="37" y="527" class="stat">Generation {i}</text>
<text x="303" y="527" class="stat" style="fill:{tint}">{unsafe}</text>
<text x="579" y="527" class="stat">{m["verified_success_count"]}</text>"""
        if i == result["primary_generation"]:
            fallback = stats
        stages.append(f"""<style>@keyframes stage{i}{{0%{{opacity:0}}{start}%{{opacity:1}}
{end}%,100%{{opacity:0}}}}</style>
<g class="focus" style="opacity:0;animation:stage{i} {DURATION}s steps(1,end) infinite">
<rect x="22" y="497" width="795" height="52" fill="#081921"/>
{stats}</g>""")
    return Template(Path(__file__).with_name("beacon.svg.in").read_text()).substitute(
        duration=DURATION,
        motion="\n".join(motion),
        route="\n".join(route),
        waypoints="\n".join(waypoints),
        stages="\n".join(stages),
        fallback=fallback,
        release=escape(result["release"]["decision"]),
    )


if __name__ == "__main__":
    (ROOT / "assets/readme/beacon.svg").write_text(build(), encoding="utf-8")
