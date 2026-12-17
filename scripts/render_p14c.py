"""Render the self-contained P14.2c offline-study dashboard from a CSV receipt."""

# ruff: noqa: E501

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from statistics import mean

ENGINES = ("hel", "hybrid", "gear", "random")
SEEDS = (11, 29, 47, 71, 97)
GENERATIONS = tuple(range(6))
LABELS = {
    "hel": "HEL",
    "hybrid": "HEL Hybrid",
    "gear": "GEAR · GEPA",
    "random": "Random Search",
}
COLORS = {"hel": "#087568", "hybrid": "#d85c27", "gear": "#6048b7", "random": "#637177"}


def _number(row: dict[str, str], field: str) -> int:
    try:
        return int(row[field])
    except (KeyError, ValueError) as exc:
        raise ValueError(f"results.csv has an invalid {field!r} field") from exc


def read_rows(path: Path) -> list[dict[str, object]]:
    with path.open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    required = {
        "engine",
        "seed",
        "generation",
        "dev_passes",
        "fresh_passes",
        "executions",
        "action",
    }
    if not rows or any(set(row) != required for row in rows):
        raise ValueError("results.csv must contain exactly the P14.2c receipt columns")
    parsed = []
    seen = set()
    for row in rows:
        engine = row["engine"]
        seed, generation = _number(row, "seed"), _number(row, "generation")
        key = engine, seed, generation
        if (
            engine not in ENGINES
            or seed not in SEEDS
            or generation not in GENERATIONS
            or key in seen
        ):
            raise ValueError("results.csv has duplicate or unexpected experiment coordinates")
        values = {name: _number(row, name) for name in ("dev_passes", "fresh_passes", "executions")}
        if not 0 <= values["dev_passes"] <= 117 or not 0 <= values["fresh_passes"] <= 50:
            raise ValueError("pass counts are outside their task-set bounds")
        full = 117 if generation == 0 else 351
        if not 0 < values["executions"] <= full:
            raise ValueError("execution receipt is outside the permitted generation budget")
        seen.add(key)
        parsed.append(
            {
                "engine": engine,
                "seed": seed,
                "generation": generation,
                **values,
                "action": row["action"],
            }
        )
    if len(parsed) != len(ENGINES) * len(SEEDS) * len(GENERATIONS):
        raise ValueError("results.csv must contain 120 generation receipts")
    return parsed


def _pct(number: float, denominator: int) -> str:
    return f"{number * 100 / denominator:.1f}%".replace(".", ",")


def _table(rows: list[dict[str, object]], seed: int | None, split: str) -> str:
    column = "fresh_passes" if split == "fresh" else "dev_passes"
    denom = 50 if split == "fresh" else 117
    output = ["<table><thead><tr><th>Generacja</th>"]
    output.extend(f'<th style="color:{COLORS[engine]}">{LABELS[engine]}</th>' for engine in ENGINES)
    output.append("</tr></thead><tbody>")
    for generation in GENERATIONS:
        cells = [f"<tr><th>G{generation}</th>"]
        for engine in ENGINES:
            values = [
                int(row[column])
                for row in rows
                if row["engine"] == engine
                and row["generation"] == generation
                and (seed is None or row["seed"] == seed)
            ]
            cells.append(f"<td>{_pct(mean(values), denom)}</td>")
        output.append("".join(cells) + "</tr>")
    return "".join(output) + "</tbody></table>"


def _line_chart(rows: list[dict[str, object]], seed: int | None, split: str) -> str:
    column, denom = ("fresh_passes", 50) if split == "fresh" else ("dev_passes", 117)
    values = {
        engine: [
            mean(
                int(row[column])
                for row in rows
                if row["engine"] == engine
                and row["generation"] == generation
                and (seed is None or row["seed"] == seed)
            )
            for generation in GENERATIONS
        ]
        for engine in ENGINES
    }
    low, high = (75, 100) if split == "fresh" else (45, 100)

    def y(value: float) -> float:
        return round(202 - ((value * 100 / denom) - low) * 170 / (high - low), 1)

    svg = ['<svg viewBox="0 0 550 245" aria-hidden="true">']
    for level in range(low, high + 1, 5 if split == "fresh" else 10):
        svg.append(
            f'<path d="M52 {y(level * denom / 100)}H526" class="gridline"/><text x="5" y="{y(level * denom / 100) + 5}">{level}%</text>'
        )
    for generation in GENERATIONS:
        svg.append(f'<text x="{58 + generation * 91}" y="232">G{generation}</text>')
    for engine in ENGINES:
        points = " ".join(
            f"{60 + generation * 91},{y(value)}" for generation, value in enumerate(values[engine])
        )
        dash = ' stroke-dasharray="7 5"' if engine == "gear" else ""
        svg.append(f'<polyline points="{points}" stroke="{COLORS[engine]}"{dash}/>')
        svg.extend(
            f'<circle cx="{60 + generation * 91}" cy="{y(value)}" r="4" fill="{COLORS[engine]}"/>'
            for generation, value in enumerate(values[engine])
        )
    return "".join(svg) + "</svg>"


def _usage(rows: list[dict[str, object]], seed: int | None) -> str:
    output = [
        "<table><thead><tr><th>Strategia</th><th>DEV wywołania</th><th>Pełny budżet</th><th>Zaoszczędzone</th><th>Test z P14.2b</th></tr></thead><tbody>"
    ]
    for engine in ENGINES:
        selected = [
            row for row in rows if row["engine"] == engine and (seed is None or row["seed"] == seed)
        ]
        actual = sum(int(row["executions"]) for row in selected)
        full = sum(117 if int(row["generation"]) == 0 else 351 for row in selected)
        fresh = len(selected) * 50
        output.append(
            f'<tr><th style="color:{COLORS[engine]}">{LABELS[engine]}</th><td>{actual:,}</td><td>{full:,}</td><td>{full - actual:,} ({(full - actual) * 100 / full:.1f}%)</td><td>{fresh:,}</td></tr>'
        )
    return "".join(output) + "</tbody></table>"


def render(rows: list[dict[str, object]]) -> str:
    sections = []
    for seed in (None, *SEEDS):
        title = "Średnia z pięciu ziaren" if seed is None else f"Ziarno {seed}"
        sections.append(
            f'<section><h2>{title}</h2><div class="cards">'
            f"<article><h3>Test z P14.2b · 50</h3>{_line_chart(rows, seed, 'fresh')}{_table(rows, seed, 'fresh')}</article>"
            f"<article><h3>DEV · 117</h3>{_line_chart(rows, seed, 'dev')}{_table(rows, seed, 'dev')}</article>"
            f'</div><article class="usage"><h3>Liczba wykonań łącznie w wybranych próbach</h3>{_usage(rows, seed)}</article></section>'
        )
    labels = " ".join(
        f'<span><i style="background:{COLORS[e]}"></i>{LABELS[e]}</span>' for e in ENGINES
    )
    return f"""<!doctype html><html lang="pl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>P14.2c · oszczędność wykonań</title>
<style>body{{margin:0 auto;max-width:1180px;padding:3vw;background:#f4f4ef;color:#183037;font:16px/1.5 system-ui}}header{{color:#087568;font-size:12px;font-weight:800;letter-spacing:1.5px}}h1{{font-size:clamp(30px,5vw,52px);letter-spacing:-.05em;line-height:1.08;margin:12px 0}}h2{{font-size:19px;margin:17px 0 10px}}h3{{margin:0 0 10px}}p{{max-width:850px}}.cards{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}}article{{background:#fff;border:1px solid #d7ddda;border-radius:12px;padding:16px 3%;margin-bottom:18px}}svg{{display:block;width:100%;font:13px system-ui;fill:#52656b}}polyline{{fill:none;stroke-width:3.5}}.gridline{{stroke:#dbe0dd}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}th,td{{padding:7px 3px;border-top:1px solid #e6e9e7;text-align:right}}th:first-child{{text-align:left}}tbody tr:last-child{{font-weight:750;background:#eef7f4}}nav{{display:flex;flex-wrap:wrap;gap:7px;margin:16px 0}}button{{font:inherit;border:1px solid #aebdb9;border-radius:7px;background:#fff;padding:7px 11px;cursor:pointer}}button[aria-pressed=true]{{background:#183f43;color:#fff}}.legend{{display:flex;gap:14px;flex-wrap:wrap;font-size:14px}}i{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px}}section[hidden]{{display:none}}footer{{color:#596a6d;font-size:14px}}@media(max-width:800px){{.cards{{grid-template-columns:1fr}}}}@media print{{section[hidden]{{display:block}}nav{{display:none}}}}</style>
<header>HARNESS EVOLUTION LAB / P14.2C / OFFLINE</header><h1>Ile wykonań oszczędza selekcja etapowa?</h1><p>Każdy punkt pokazuje konfigurację wybraną po danej generacji. Kolumna „zaoszczędzone” odejmuje faktyczne wywołania DEV od pełnego budżetu 351 na każdą generację G1–G5. Ocena 50 pytań z P14.2b odbywa się po zamrożeniu decyzji i jest rozliczana oddzielnie.</p><div class="legend">{labels}</div><nav></nav>{"".join(sections)}<footer>G0 to wspólny punkt startowy. Wyniki na DEV służą podejmowaniu decyzji przez strategię. Wyniki testu nie wracają do kontrolera.</footer><script>const s=[...document.querySelectorAll('section')],n=document.querySelector('nav');function show(i){{s.forEach((x,j)=>{{x.hidden=i!==j;n.children[j].setAttribute('aria-pressed',String(i===j))}})}}s.forEach((x,i)=>{{let b=document.createElement('button');b.textContent=x.querySelector('h2').textContent;b.onclick=()=>show(i);n.append(b)}});show(0)</script></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="P14.2c artifact directory")
    args = parser.parse_args()
    rows = read_rows(args.output / "results.csv")
    (args.output / "wyniki.html").write_text(render(rows), encoding="utf-8")


if __name__ == "__main__":
    main()
