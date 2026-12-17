"""Check the published lighthouse artwork against the underlying studies."""

import json
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts import render_beacon, render_orders

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets/readme"


def test_lighthouse_assets_are_current():
    assert (ASSETS / "orders.svg").read_text() == render_orders.build()
    assert (ASSETS / "beacon.svg").read_text() == render_beacon.build()


def test_orders_panels_use_their_own_sample_and_a_common_scale():
    source = json.loads((ROOT / "docs/research/orders/aggregates.json").read_bytes())
    svg = ElementTree.parse(ASSETS / "orders.svg")
    panels = svg.findall(".//{*}g[@class='slide']")
    # A static viewer must see exactly one comparison.
    assert [p.get("opacity") for p in panels] == ["1", "0", "0"]
    for panel, key in zip(
        panels, ("orders_v1_sealed", "orders_v2_sealed", "policy_only_pilot"), strict=True
    ):
        study = source[key]
        text = " ".join(panel.itertext())
        assert f"{study['tasks']} tasks" in text
        if key == "policy_only_pilot":
            assert "SELECTION" in text and "Policy alone" in text
            scores = next(m for m in study["models"] if m["display_name"] == "Claude Haiku 5.5")
            first = scores["policy_only"]
        else:
            assert "SEALED HOLDOUT" in text
            scores = study["strict_success"]
            first = scores["baseline"]
        assert f"{scores['delta_pp']:+.1f} pp" in text
        bars = panel.findall(".//{*}rect[@class='score']")
        for bar, rate in zip(bars, (first, scores["promoted"]), strict=True):
            assert float(bar.attrib["width"]) / 514 == pytest.approx(rate, abs=1e-6)
