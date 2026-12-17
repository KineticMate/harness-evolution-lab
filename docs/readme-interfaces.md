# README interface evidence

The README dashboard image is a local capture from a fresh, isolated artifact
store. It runs one deterministic `search-agent` evolution round against the
public `search-v1` dataset. The run writes no provider request or harness
change. Its source contains only aggregate release information, and the
dashboard generator prevents sealed task identifiers and queries from reaching
the generated pages.

Use the [quickstart](../README.md#quickstart) environment for HEL. The screenshot step also requires Playwright and its Chromium browser in the Python environment running the capture.

```bash
stage=$(mktemp -d)
HEL_ARTIFACTS="$stage" .venv/bin/hel evolve --harness harnesses/search-agent --dataset search-v1 --rounds 1 --candidates 2 --strategy full --seed 11
HEL_ARTIFACTS="$stage" .venv/bin/hel dashboard build --out "$stage/dashboard"
STAGE="$stage" python3 -c 'import os; from pathlib import Path; from playwright.sync_api import sync_playwright; p=Path(os.environ["STAGE"]) / "dashboard" / "index.html"; out=Path("assets/readme/dashboard.png").resolve();
with sync_playwright() as pw:
    browser=pw.chromium.launch(); page=browser.new_page(viewport={"width": 1200, "height": 760}, color_scheme="dark"); page.goto(p.resolve().as_uri()); page.screenshot(path=str(out), full_page=False); browser.close()'
```

The MCP example starts `hel mcp serve` over stdio with a temporary artifact store.
It stays in the public DEV split and evaluates one deterministic task:

```bash
.venv/bin/python -m pip install -e '.[mcp]'
.venv/bin/python -m examples.mcp_demo
```

The MCP transport exposes only DEV and SELECTION. Its tool service refuses
sealed holdout access, approval, promotion and rollback.
