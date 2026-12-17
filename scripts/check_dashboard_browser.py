"""Optional Chromium smoke check for a populated local dashboard (Playwright)."""

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    site = parser.parse_args().site.resolve()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (360, 1280):
            page = browser.new_page(viewport={"width": width, "height": 820})
            page.goto((site / "index.html").as_uri())
            page.keyboard.press("Tab")
            assert page.locator(".skip:focus").count() == 1
            page.keyboard.press("Enter")
            assert page.locator("#content:focus").count() == 1
            page.locator('nav [href="lineage.html"]').click()
            assert page.url.endswith("lineage.html")
            pages = [*sorted(site.glob("*.html"))]
            for part in ("run", "diff", "exp", "round"):
                pages.extend(sorted((site / part).glob("*.html"))[:2])
            filters = 0
            overflow = []
            for path in pages:
                page.goto(path.as_uri())
                if page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
                    overflow.append(path.name)
                field = page.locator("input.filter").first
                if field.count():
                    field.fill("hel-no-matching-task-9bb449")
                    field.press("Escape")
                    assert not field.input_value()
                    filters += 1
            print(width, len(pages), "views", filters, "filters, overflow", overflow)
            assert filters and not overflow
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
