"""Generate the README lighthouse from the archived Orders aggregates."""

from html import escape
from pathlib import Path
from string import Template
from xml.etree import ElementTree

from scripts.evidence import orders

TEMPLATE = Path(__file__).with_name("charts") / "orders.svg.in"
SCALE = 514  # x=566..1080 is always 0..100%.


def percent(rate):
    if not 0 <= rate <= 1:
        raise ValueError("Invalid Orders success rate")
    return "100%" if rate == 1 else f"{rate:.1%}"


def bar(label, rate, y, color):
    width = SCALE * rate
    return f"""<g transform="translate(566 {y})">
  <text>{label}</text>
  <text class="value" x="{SCALE}" text-anchor="end" style="fill:{color}">{percent(rate)}</text>
  <rect y="17" width="{SCALE}" height="15" rx="3" fill="#27444f"/>
  <rect class="score" y="17" width="{width:.3f}" height="15" rx="3" fill="{color}"/>
  <path class="glint" d="M0 24.5H{width:.3f}" stroke="#fff9cd" stroke-width="15"
    pathLength="100" stroke-dasharray="11 110" opacity="0"/>
</g>"""


def panel(index, title, split, study, scores, base):
    first = "Policy alone" if base == "policy_only" else "Baseline"
    lo, hi = scores["ci_95_pp"]
    interval = ", ".join(f"{bound:+.1f}" if bound else "0" for bound in (lo, hi))
    count = study["tasks"]
    repeats = (
        study["runs_per_task_per_harness"] if base == "policy_only" else study["runs_per_task"]
    )
    # Negative delays start each panel at a different point on the same timeline.
    delay = (0, -12, -6)[index]
    dots = "".join(
        f'<rect x="{1016 + 23 * i}" y="148" width="17" height="4" '
        f'fill="{"#ffda91" if i == index else "#385d66"}"/>'
        for i in range(3)
    )
    caption = (
        f"{title}, {split.lower()}, {count} tasks, {repeats} runs per task and harness. "
        f"{first} {percent(scores[base])}, revised harness {percent(scores['promoted'])}."
    )
    svg = f"""<g class="slide" opacity="{int(index == 0)}" style="animation-delay:{delay}s">
  <text x="564" y="119" class="heading">{title}</text>
  <text x="1080" y="111" class="small" text-anchor="end">{split}</text>
  <text x="566" y="157" style="fill:#afd0cd">{count} tasks × {repeats} runs per harness</text>
  {dots}
  {bar(first, scores[base], 218, "#ffb48b")}
  {bar("Revised harness", scores["promoted"], 302, "#77e6bf")}
  <text x="564" y="420" class="gain">{scores["delta_pp"]:+.1f} pp</text>
  <text x="1080" y="417" text-anchor="end">95% CI [{interval}] pp</text>
</g>"""
    return caption, svg


def build():
    data = orders()
    panels = []
    for i, key in enumerate(("orders_v1_sealed", "orders_v2_sealed")):
        study = data[key]
        if study["model"] != "claude-haiku-5-5":
            raise ValueError("Review the lighthouse model label")
        panels.append(
            panel(
                i, f"Orders v{i + 1}", "SEALED HOLDOUT", study, study["strict_success"], "baseline"
            )
        )
    pilot = data["policy_only_pilot"]
    (haiku,) = [row for row in pilot["models"] if row["display_name"] == "Claude Haiku 5.5"]
    panels.append(panel(2, "Policy pilot", "SELECTION", pilot, haiku, "policy_only"))
    svg = Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        description=escape(" ".join(caption for caption, _ in panels)),
        panels="\n".join(svg for _, svg in panels),
    )
    ElementTree.fromstring(svg)
    return svg
