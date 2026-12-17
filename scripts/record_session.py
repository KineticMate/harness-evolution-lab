#!/usr/bin/env python3
"""Record a headless Claude Code session and render it as an asciinema cast and HTML.

record: run `claude -p ... --output-format stream-json --verbose` and save every event
        with the time it arrived (JSONL).
render: turn that JSONL into an asciinema v2 `.cast` and a self-contained HTML page.

Usage:
    scripts/record_session.py record OUT.jsonl -- claude -p "..." --output-format stream-json ...
    scripts/record_session.py render OUT.jsonl --cast OUT.cast --html OUT.html --title TITLE
"""

from __future__ import annotations

import argparse
import html
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

RESULT_LINES = 14
ARG_CHARS = 240
WIDTH = 110

ANSI = {"dim": "\x1b[2m", "tool": "\x1b[36m", "result": "\x1b[33m", "bold": "\x1b[1m"}
RESET = "\x1b[0m"


def record(out: Path, command: list[str]) -> int:
    start = time.monotonic()
    with out.open("w") as sink:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                event = {"type": "raw", "text": line}
            sink.write(json.dumps({"t": round(time.monotonic() - start, 3), "event": event}))
            sink.write("\n")
            sink.flush()
        return proc.wait()


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return json.dumps(content)


def _short_tool(name: str) -> str:
    return name.removeprefix("mcp__hel__")


def blocks(events: list[dict[str, Any]]) -> list[tuple[float, str, str]]:
    """(time, style, text) for each displayed block, in order."""
    out: list[tuple[float, str, str]] = []
    for row in events:
        t, event = row["t"], row["event"]
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            hel_tools = sorted(
                _short_tool(n) for n in event.get("tools", []) if n.startswith("mcp__hel__")
            )
            out.append(
                (
                    t,
                    "dim",
                    f"session start  model={event.get('model')}  "
                    f"hel MCP tools: {', '.join(hel_tools)}",
                )
            )
        elif kind == "user" and isinstance(event.get("message", {}).get("content"), str):
            out.append((t, "bold", "> " + event["message"]["content"]))
        elif kind == "assistant":
            for part in event.get("message", {}).get("content", []):
                if part.get("type") == "text" and part["text"].strip():
                    out.append((t, "text", part["text"].strip()))
                elif part.get("type") == "tool_use":
                    args = json.dumps(part.get("input", {}), ensure_ascii=False)
                    out.append(
                        (t, "tool", f"→ {_short_tool(part['name'])} {_clip(args, ARG_CHARS)}")
                    )
        elif kind == "user":
            for part in event.get("message", {}).get("content", []):
                if isinstance(part, dict) and part.get("type") == "tool_result":
                    lines = _result_text(part.get("content")).splitlines()
                    shown = [_clip(line, WIDTH) for line in lines[:RESULT_LINES]]
                    if len(lines) > RESULT_LINES:
                        shown.append(f"… ({len(lines) - RESULT_LINES} more lines)")
                    out.append((t, "result", "← " + "\n  ".join(shown)))
        elif kind == "result":
            cost = event.get("total_cost_usd")
            out.append(
                (
                    t,
                    "dim",
                    f"session end  turns={event.get('num_turns')}  "
                    f"duration={event.get('duration_ms', 0) / 1000:.0f}s  "
                    f"Claude Code cost estimate=USD {cost:.2f}"
                    if isinstance(cost, (int, float))
                    else "session end",
                )
            )
    return out


def render_cast(shown: list[tuple[float, str, str]], title: str, path: Path) -> None:
    header = {
        "version": 2,
        "width": WIDTH,
        "height": 40,
        "title": title,
        "idle_time_limit": 2.0,
        "env": {"TERM": "xterm-256color"},
    }
    with path.open("w") as sink:
        sink.write(json.dumps(header) + "\n")
        for t, style, text in shown:
            body = text.replace("\n", "\r\n")
            color = ANSI.get(style, "")
            frame = f"{color}{body}{RESET if color else ''}\r\n\r\n"
            sink.write(json.dumps([t, "o", frame], ensure_ascii=False) + "\n")


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; --bg:#fbfbfa; --fg:#1f1f1e; --dim:#6b6b68; --tool:#0b6e79;
  --res:#7a5a00; --line:#e4e3df; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#1b1b1a; --fg:#ecebe7; --dim:#9a9993;
  --tool:#5cc3cf; --res:#e0b84f; --line:#33332f; }} }}
body {{ background:var(--bg); color:var(--fg); margin:0;
  font:14px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; }}
main {{ max-width: 980px; margin: 0 auto; padding: 24px 16px 64px; }}
h1 {{ font-size: 18px; margin: 0 0 4px; }}
p.sub {{ color: var(--dim); margin: 0 0 20px; }}
.b {{ white-space: pre-wrap; word-break: break-word; padding: 8px 0;
  border-top: 1px solid var(--line); }}
.t {{ color: var(--dim); font-size: 12px; float: right; padding-left: 12px; }}
.dim {{ color: var(--dim); }} .tool {{ color: var(--tool); }} .result {{ color: var(--res); }}
.bold {{ font-weight: 600; }}
</style></head><body><main>
<h1>{title}</h1><p class="sub">{subtitle}</p>
{body}
</main></body></html>
"""


def render_html(shown: list[tuple[float, str, str]], title: str, subtitle: str, path: Path) -> None:
    rows = [
        f'<div class="b {style}"><span class="t">{t:6.1f}s</span>{html.escape(text)}</div>'
        for t, style, text in shown
    ]
    path.write_text(
        PAGE.format(title=html.escape(title), subtitle=html.escape(subtitle), body="\n".join(rows))
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("out", type=Path)
    rec.add_argument("command", nargs=argparse.REMAINDER)
    ren = sub.add_parser("render")
    ren.add_argument("events", type=Path)
    ren.add_argument("--cast", type=Path, required=True)
    ren.add_argument("--html", type=Path, required=True)
    ren.add_argument("--title", default="Claude Code drives HEL through MCP")
    ren.add_argument("--subtitle", default="")
    args = parser.parse_args()
    if args.cmd == "record":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        return record(args.out, command)
    events = [json.loads(line) for line in args.events.read_text().splitlines() if line]
    shown = blocks(events)
    render_cast(shown, args.title, args.cast)
    render_html(shown, args.title, args.subtitle, args.html)
    print(f"{len(shown)} blocks -> {args.cast}, {args.html}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
