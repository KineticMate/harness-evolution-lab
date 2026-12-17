"""Escape-by-default HTML building blocks for the static dashboard.

Every string that is not a :class:`Safe` is escaped when it is placed in a tag. Span
inputs and outputs, model replies, tool outputs, task queries and diffs are untrusted
text; they only ever reach a page through :func:`esc`, :func:`tag` or :func:`pre`.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
from collections.abc import Iterable
from typing import Any


class Safe(str):
    """Markup that has already been built or escaped. Never wrap untrusted text in it."""

    __slots__ = ()


Child = Any  # str (escaped), Safe (kept), numbers, None (dropped) or an iterable of these


def esc(value: Any) -> Safe:
    if isinstance(value, Safe):
        return value
    if value is None:
        return Safe("")
    return Safe(html.escape(str(value), quote=True))


def join(children: Iterable[Child]) -> Safe:
    parts: list[str] = []
    for child in children:
        if child is None:
            continue
        if isinstance(child, str | int | float):
            parts.append(esc(child))
        else:
            parts.append(join(child))
    return Safe("".join(parts))


_VOID = {"meta", "br", "hr", "input", "link"}


def tag(element: str, /, *children: Child, **attrs: Any) -> Safe:
    """``tag("a", "text", href="x", cls="y")``. Attribute values are escaped too.

    ``cls`` maps to ``class``; a trailing underscore is dropped (``for_``); other
    underscores become dashes (``data_kind`` -> ``data-kind``). ``None`` and ``False``
    omit the attribute, ``True`` writes it bare.
    """
    rendered: list[str] = []
    for key, value in attrs.items():
        if value is None or value is False:
            continue
        name_ = "class" if key == "cls" else key.rstrip("_").replace("_", "-")
        rendered.append(f" {name_}" if value is True else f' {name_}="{esc(value)}"')
    opening = f"<{element}{''.join(rendered)}>"
    if element in _VOID:
        return Safe(opening)
    return Safe(f"{opening}{join(children)}</{element}>")


def link(href: str | None, /, *children: Child, **attrs: Any) -> Safe:
    """A link, or plain text when the target page was not generated."""
    if href is None:
        return join(children)
    return tag("a", *children, href=href, **attrs)


MAX_PAYLOAD_CHARS = 20_000


def to_json(value: Any) -> str:
    text = json.dumps(value, indent=2, ensure_ascii=False, default=str)
    if len(text) > MAX_PAYLOAD_CHARS:
        extra = len(text) - MAX_PAYLOAD_CHARS
        text = text[:MAX_PAYLOAD_CHARS] + f"\n... ({extra} more characters not shown)"
    return text


def pre(value: Any, cls: str | None = None) -> Safe:
    text = value if isinstance(value, str) else to_json(value)
    return tag("pre", text, cls=cls)


def diff_block(diff: str) -> Safe:
    """A unified diff with added and removed lines marked. The text is escaped."""
    lines: list[Safe] = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---")):
            kind = "meta"
        elif line.startswith("@@"):
            kind = "hunk"
        elif line.startswith("+"):
            kind = "add"
        elif line.startswith("-"):
            kind = "del"
        else:
            kind = None
        lines.append(tag("span", line + "\n", cls=f"d-{kind}" if kind else None))
    return tag("pre", lines, cls="diff")


class Num:
    """A table cell aligned right (numbers)."""

    __slots__ = ("content",)

    def __init__(self, content: Child) -> None:
        self.content = content


def _cell(name: str, cell: Child) -> Safe:
    if isinstance(cell, Num):
        return tag(name, cell.content, cls="num")
    return tag(name, cell)


def table(
    headers: list[Child],
    rows: Iterable[list[Child]],
    *,
    id_: str | None = None,
    row_cls: list[str | None] | None = None,
) -> Safe:
    head = tag("thead", tag("tr", [_cell("th", h) for h in headers]))
    body_rows = []
    for i, row in enumerate(rows):
        cls = row_cls[i] if row_cls and i < len(row_cls) else None
        body_rows.append(tag("tr", [_cell("td", cell) for cell in row], cls=cls))
    return tag("div", tag("table", head, tag("tbody", body_rows), id=id_), cls="scroll")


def badge(text: str, kind: str = "neutral") -> Safe:
    return tag("span", text, cls=f"badge b-{kind}")


# ------------------------------------------------------------------ formatting


def pp(value: float | None, digits: int = 2) -> str:
    return "–" if value is None else f"{value:+.{digits}f} pp"


def mult(value: float | None) -> str:
    return "–" if value is None else f"{value:.2f}×"


def ci(bounds: Any) -> str:
    if not bounds:
        return "–"
    low, high = bounds
    return f"[{low:+.2f}, {high:+.2f}]"


def rate(value: float | None) -> str:
    return "–" if value is None else f"{value:.3f}"


def short(sha: str | None) -> str:
    return "–" if not sha else sha[:12]


def delta_kind(value: float | None) -> str:
    if value is None or abs(value) < 1e-9:
        return "neutral"
    return "good" if value > 0 else "bad"


def delta_bar(value: float, scale: float = 100.0) -> Safe:
    """A horizontal bar centred on zero; the number stays the source of truth."""
    width = min(50.0, abs(value) / scale * 50.0)
    side = "pos" if value >= 0 else "neg"
    return tag(
        "span",
        tag("span", cls=f"bar-{side}", style=f"width:{width:.1f}%"),
        cls="bar",
        aria_hidden="true",
    )


# ------------------------------------------------------------------ page


CSS = """
:root{--bg:#fbfbfa;--fg:#1d1f21;--muted:#62676d;--card:#ffffff;--line:#dfe1e4;
--accent:#2457c5;--good:#17803d;--good-bg:#e3f4e8;--bad:#b42318;--bad-bg:#fbe7e5;
--warn:#8a5a00;--warn-bg:#fdf1d6;--neutral-bg:#eef0f2;--code:#f3f4f6;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#141619;--fg:#e4e6e9;--muted:#9aa1a9;
--card:#1c1f23;--line:#30353b;--accent:#7aa5ff;--good:#5bd08a;--good-bg:#173323;
--bad:#ff8a80;--bad-bg:#3d1c1a;--warn:#f2c46b;--warn-bg:#3a2e14;--neutral-bg:#2a2e33;
--code:#202328;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--accent)}
a:focus-visible,input:focus-visible,summary:focus-visible{outline:3px solid var(--accent);
outline-offset:3px}
.skip{position:absolute;left:8px;top:-48px;background:var(--card);border:1px solid var(--accent);
padding:6px 10px;border-radius:6px;z-index:2}.skip:focus{top:8px}
header{border-bottom:1px solid var(--line);background:var(--card)}
nav{max-width:1200px;margin:0 auto;padding:10px 16px;display:flex;flex-wrap:wrap;gap:4px 16px;
align-items:center}
nav .brand{font-weight:600;margin-right:8px;color:var(--fg);text-decoration:none}
nav a{text-decoration:none}
nav a[aria-current]{font-weight:600;text-decoration:underline}
main{max-width:1200px;margin:0 auto;padding:16px}
h1{font-size:1.45rem;margin:.4em 0 .2em;overflow-wrap:anywhere}
h2{font-size:1.15rem;margin:1.6em 0 .5em}
h3{font-size:1rem;margin:1.2em 0 .4em;overflow-wrap:anywhere}
.muted,.lead{color:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;
margin:12px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.stat b{display:block;font-size:1.3rem}
.stat span{color:var(--muted);font-size:.85rem}
.scroll{overflow-x:auto;margin:8px 0;-webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%;font-size:.9rem;background:var(--card)}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{font-weight:600;white-space:nowrap;background:var(--neutral-bg)}
td.num,th.num{text-align:right;white-space:nowrap}
td>code,td>a>code{white-space:nowrap;overflow-wrap:normal}
.wide{display:block;min-width:16rem}
.nowrap{white-space:nowrap}
a:has(>.stat){text-decoration:none;color:inherit}
a .stat b{color:var(--accent)}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.84rem}
code{background:var(--code);padding:0 4px;border-radius:4px;overflow-wrap:anywhere}
pre{background:var(--code);padding:10px;border-radius:6px;overflow:auto;max-height:28rem;
white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0}
pre.diff{white-space:pre}
.d-add{color:var(--good);background:var(--good-bg);display:block}
.d-del{color:var(--bad);background:var(--bad-bg);display:block}
.d-hunk{color:var(--accent);display:block}
.d-meta{color:var(--muted);display:block}
.badge{display:inline-block;padding:0 7px;border-radius:10px;font-size:.78rem;font-weight:600;
white-space:nowrap;background:var(--neutral-bg)}
.b-good{background:var(--good-bg);color:var(--good)}
.b-bad{background:var(--bad-bg);color:var(--bad)}
.b-warn{background:var(--warn-bg);color:var(--warn)}
.t-good{color:var(--good)}.t-bad{color:var(--bad)}
.bar{display:inline-block;position:relative;width:90px;height:8px;background:var(--neutral-bg);
border-radius:4px;vertical-align:middle;margin-left:6px}
.bar-pos,.bar-neg{position:absolute;top:0;height:8px;border-radius:4px}
.bar-pos{left:50%;background:var(--good)}
.bar-neg{right:50%;background:var(--bad)}
details{margin:4px 0}
summary{cursor:pointer}
ul.tree,ul.tree ul{list-style:none;padding-left:18px;margin:0;border-left:1px dashed var(--line)}
ul.tree{padding-left:4px;border-left:0}
ul.tree li{margin:6px 0}
.span-head{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline}
.cols{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
@media (max-width:760px){body{font-size:14px}nav{gap:4px 12px;padding:8px 12px}main{padding:12px}
.cols{grid-template-columns:minmax(0,1fr)}.bar{display:none}
.stat b{font-size:1.15rem}.wide{min-width:12rem}}
.same{color:var(--muted)}
.differs{background:var(--warn-bg)}
input.filter{width:100%;max-width:420px;padding:6px 8px;border:1px solid var(--line);
border-radius:6px;background:var(--card);color:var(--fg);font:inherit;margin:6px 0}
svg text{fill:var(--muted);font-size:11px}
footer{max-width:1200px;margin:24px auto;padding:0 16px;color:var(--muted);font-size:.8rem}
"""

FILTER_JS = """
document.querySelectorAll('input.filter').forEach(function (box) {
  var target = document.getElementById(box.getAttribute('data-target'));
  if (!target) { return; }
  box.addEventListener('input', function () {
    var needle = box.value.toLowerCase();
    target.querySelectorAll('tbody tr').forEach(function (row) {
      row.hidden = needle !== '' && row.textContent.toLowerCase().indexOf(needle) === -1;
    });
  });
  box.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && box.value !== '') {
      box.value = '';
      box.dispatchEvent(new Event('input'));
      event.preventDefault();
    }
  });
});
"""

NAV = [
    ("index.html", "Overview"),
    ("experiments.html", "Experiments"),
    ("evolution.html", "Evolution"),
    ("lineage.html", "Lineage"),
    ("releases.html", "Releases"),
    ("registry.html", "Registry"),
    ("runs.html", "Runs"),
    ("coverage.html", "Flow coverage"),
]


def _script_hash(script: str) -> str:
    digest = hashlib.sha256(script.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def page(title: str, body: Child, *, depth: int = 0, current: str | None = None) -> str:
    """A complete, self-contained page. ``depth`` is the directory level below the site root.

    The Content-Security-Policy allows no network access and only the one inline script
    shipped here (by hash), so even text that escaped escaping could not run.
    """
    root = "../" * depth
    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
        f"script-src {_script_hash(FILTER_JS)}; base-uri 'none'; form-action 'none'"
    )
    nav = tag(
        "nav",
        tag("a", "HEL dashboard", href=f"{root}index.html", cls="brand"),
        [
            tag("a", label, href=f"{root}{href}", aria_current="page" if href == current else None)
            for href, label in NAV
        ],
    )
    document = join(
        [
            Safe("<!doctype html>\n"),
            tag(
                "html",
                tag(
                    "head",
                    tag("meta", charset="utf-8"),
                    tag("meta", name="viewport", content="width=device-width, initial-scale=1"),
                    tag("meta", http_equiv="Content-Security-Policy", content=csp),
                    tag("meta", name="referrer", content="no-referrer"),
                    tag("title", f"{title} · HEL"),
                    tag("style", Safe(CSS)),
                ),
                tag(
                    "body",
                    tag("a", "Skip to content", href="#content", cls="skip"),
                    tag("header", nav),
                    tag("main", body, id="content", tabindex="-1"),
                    tag(
                        "footer",
                        "Static snapshot of the local artifact store, generated by "
                        "`hel dashboard build`. Read-only; the SEALED split is shown as "
                        "aggregates only. Use Tab to move through links and controls. "
                        "Table filters update as you type; Escape clears the focused filter.",
                    ),
                    tag("script", Safe(FILTER_JS)),
                ),
                lang="en",
            ),
        ]
    )
    return document + "\n"


def filter_box(target: str, placeholder: str = "Filter rows") -> Safe:
    return tag(
        "input",
        cls="filter",
        type="search",
        placeholder=placeholder,
        aria_label=placeholder,
        data_target=target,
    )
