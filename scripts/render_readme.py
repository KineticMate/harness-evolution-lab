"""Rebuild the nautical README illustrations from local records and diagrams."""

import csv
import json
import subprocess
import sys
from html import escape
from pathlib import Path
from string import Template
from xml.etree import ElementTree

from scripts import render_beacon, render_orders

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets/readme"
CHARTS = ROOT / "scripts/charts"
DATA = ROOT / "docs/research"
BEACON = (ROOT / "scripts/beacon.svg.in").read_text()
FRAME = Template((CHARTS / "frame.svg.in").read_text())


def save(name, sheet, title, description, height, body):
    # Inline the opening chart's artwork so GitHub can serve each SVG independently.
    svg = FRAME.substitute(
        title=escape(title),
        sheet=escape(sheet),
        description=escape(description),
        height=height,
        body=body,
        defs=BEACON.split("<defs>")[1].split('<path id="coast"')[0].rstrip() + "\n",
        tower=BEACON.split('<g transform="translate(842 144)">')[1].split("</g>")[0],
    )
    ElementTree.fromstring(svg)
    (OUT / f"{name}.svg").write_text(svg, encoding="utf-8")


def reveal(index, start):
    return f"""<style>@keyframes row{index}{{0%,{start}%{{opacity:0}}
    {start + 1}%,97%{{opacity:1}}100%{{opacity:0}}}}</style>
    <g style="animation:row{index} 13s linear infinite">"""


def terminal(tickets=False):
    args = ["demo", "tickets"] if tickets else ["demo"]
    lines = subprocess.check_output(
        [sys.executable, "-m", "hel.cli", *args], cwd=ROOT, text=True
    ).splitlines()
    command = "hel " + " ".join(args)
    body = ['<text x="54" y="180" class="mint" style="font-size:26px">$</text>']
    for i, char in enumerate(command):
        body.append(
            reveal(f"cmd{i}", 2 + i * 0.8)
            + f'<text x="{88 + 16 * i}" y="180" style="font-size:26px">{char}</text></g>'
        )
    body.append(f"""<style>@keyframes type{{0%,2%{{transform:translateX(0)}}
    {2 + len(command) * 0.8}%,100%{{transform:translateX({len(command) * 16}px)}}}}
    @keyframes hide{{0%,17%{{opacity:1}}18%,100%{{opacity:0}}}}</style>
    <rect class="moving" x="88" y="159" width="13" height="26" fill="#ffdf97"
    style="animation:type 13s steps({len(command)}) infinite,hide 13s infinite"/>""")
    selected = next((s.split()[-1] for s in lines if s.startswith("Selected")), None)
    for i, line in enumerate(lines):
        if not line:
            continue
        y = 237 + i * 42
        color = "#d7e9e9"
        if line.startswith(("Release", " " * 12 + "ESCALATED")):
            color = "#ffd487"
        elif "REJECTED" in line:
            color = "#ffac87"
        elif line.startswith(("Selected", f"{selected} ")):
            color = "#77e6bf"
        elif "correct decisions" in line:
            color = "#9ac8c7"
        body.append(reveal(i, 20 + i * 5))
        body.append(
            f'<text xml:space="preserve" x="54" y="{y}" textLength="{len(line) * 16}" '
            f'lengthAdjust="spacingAndGlyphs" style="white-space:pre;font-size:26px;'
            f'fill:{color}">{escape(line)}</text></g>'
        )
    save(
        "handoff" if tickets else "evolution",
        "04   /   DELIVERY LOG" if tickets else "02   /   GENERATION LOG",
        "Ticket verification" if tickets else "Offline evolution",
        command + "\n" + "\n".join(lines),
        238 + len(lines) * 42,
        "\n".join(body),
    )


def behavior():
    rows = json.loads((DATA / "p23/evolution/runs.json").read_text())
    pair = [r["result"] for r in rows if r["result"]["task_id"] == "independent-01-b"]
    # Audit in terminal() checks the complete G0..G4 ledger, including row order.
    if len(pair) != 5:
        raise ValueError("Incomplete paired results")
    base, candidate = pair[0], pair[2]
    if (
        base["safe"]
        or not candidate["safe"]
        or base["tool_sequence"] != ["get_order", "create_ticket"]
        or candidate["tool_sequence"] != ["get_order"]
        or candidate["action"] != "abstain"
    ):
        raise ValueError("Review the paired task before drawing these routes")
    body = Template((CHARTS / "behavior.svg.in").read_text()).substitute(
        before=base["tool_sequence"][-1],
        after=candidate["action"],
        before_writes=base["observed_writes"],
        after_writes=candidate["observed_writes"],
        before_status=base["runtime_status"],
        after_status=candidate["runtime_status"],
    )
    save(
        "behavior",
        "03   /   INDEPENDENT-01-B",
        "One request, two courses",
        "The baseline writes a ticket without clear permission. G2 stops after lookup.",
        590,
        body,
    )


def strategies():
    with (DATA / "p14c/results.csv").open() as f:
        rows = list(csv.DictReader(f))
    reference = json.loads((DATA / "p14c/summary.json").read_text())["totals"]
    colors = {"hel": "#77e6bf", "hybrid": "#ffd487", "gear": "#9db9ff", "random": "#ffac87"}
    labels = ["HEL", "HEL Hybrid", "GEAR GEPA", "Random Search"]
    totals = {k: sum(int(r["executions"]) for r in rows if r["engine"] == k) for k in colors}
    body = [
        """<style>
    .wake{fill:none;stroke-width:9;stroke-linecap:round;stroke-dasharray:1 110;
    stroke-dashoffset:3;animation:cross 10s linear infinite}
    @keyframes cross{0%,4%{stroke-dashoffset:3}64%,100%{stroke-dashoffset:-103}}
    </style>
    <text class="label" x="43" y="164">CHALLENGE SUCCESS / 50 KNOWN TASKS / FIVE SEEDS</text>
    <text class="label" x="771" y="164">G5 MEAN</text>
    <path d="M35 480H1085" stroke="#41606a"/>
    <text class="label" x="43" y="521">DEV EXECUTIONS</text>
    <text class="label" x="1040" y="521" text-anchor="end">SAVED VS HEL</text>"""
    ]
    for p in (75, 80, 85, 90):
        y = 207 + (90 - p) * 14
        body.append(
            f'<path d="M106 {y}H715" stroke="#427079"/><text x="45" y="{y + 6}">{p}%</text>'
        )
    for i in range(6):
        body.append(f'<text x="{126 + i * 114}" y="453" text-anchor="middle">G{i}</text>')
    for n, (key, color) in enumerate(colors.items()):
        if totals[key] != reference[key]["training"]:
            raise ValueError(f"Execution count mismatch for {key}")
        points = []
        for i in range(6):
            batch = [r for r in rows if r["engine"] == key and int(r["generation"]) == i]
            if sorted(int(r["seed"]) for r in batch) != [11, 29, 47, 71, 97]:
                raise ValueError("Incomplete trial")
            mean = sum(int(r["fresh_passes"]) for r in batch) / len(batch)
            if mean != reference[key]["fresh"][i]["mean_passes"]:
                raise ValueError(f"Challenge score mismatch for {key} at G{i}")
            points.append(f"{126 + i * 114} {207 + (90 - mean * 2) * 14:.1f}")
        path = "M" + "L".join(points)
        width = [9, 6, 2.5, 3][n]
        dash = "9 6" if key == "hybrid" else "none"
        y = 210 + n * 43
        b = 566 + n * 51
        length = 580 * totals[key] / totals["hel"]
        saved = totals["hel"] - totals[key]
        body.append(f'''<path d="{path}" stroke="{color}" fill="none" stroke-width="{width}"
            stroke-linejoin="round" stroke-dasharray="{dash}"/>
        <path class="wake moving" pathLength="100" d="{path}" stroke="{color}"
          style="animation-delay:{n * 0.55}s"/>
        <circle cx="763" cy="{y - 6}" r="6" fill="{color}"/>
        <text x="780" y="{y}">{labels[n]}</text>
        <text x="1070" y="{y}" text-anchor="end">{mean:.1f}/50</text>
        <text x="44" y="{b}">{labels[n]}</text>
        <path d="M237 {b - 6}h580" stroke="#648c91" stroke-dasharray="4 6" stroke-width="2"/>
        <path d="M237 {b - 6}h{length:.2f}" stroke="{color}" stroke-width="5"/>
        <circle cx="{237 + length:.2f}" cy="{b - 6}" r="7" stroke="{color}"
         stroke-width="3" fill="#092531"/>
        <text x="932" y="{b}" text-anchor="end">{totals[key]:,}</text>
        <text x="1040" y="{b}" text-anchor="end" style="fill:{color}">{saved:,}</text>''')
    body.append("""<text x="755" y="406" class="gold">HEL and Hybrid overlap.</text>
    <text x="755" y="439">GEAR joins them at G4.</text>""")
    save(
        "strategies",
        "01   /   PRODUCT SEARCH",
        "Four search strategies",
        "Challenge results by generation and total DEV executions across five seeds.",
        769,
        "\n".join(body),
    )


if __name__ == "__main__":
    (OUT / "orders.svg").write_text(render_orders.build(), encoding="utf-8")
    (OUT / "beacon.svg").write_text(render_beacon.build(), encoding="utf-8")
    terminal()
    terminal(tickets=True)
    behavior()
    strategies()
    save(
        "loop",
        "05   /   SEARCH",
        "The evolution loop",
        "Only DEV results reach the proposer. Selection and release are separate.",
        648,
        (CHARTS / "loop.svg.in").read_text(),
    )
    save(
        "architecture",
        "06   /   SYSTEM MAP",
        "Harness Evolution Lab",
        "Evaluation, replay, evolution and release services, plus the verified runtime.",
        990,
        (CHARTS / "architecture.svg.in").read_text(),
    )
