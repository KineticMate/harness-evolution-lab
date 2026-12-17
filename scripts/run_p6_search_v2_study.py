#!/usr/bin/env python3
"""Run the frozen, offline P6 search-v2 strategy study. It never uses sealed data."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new study directory")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from hel.control.policy import load_gate
    from hel.core.harness import load_harness
    from hel.evaluation.datasets import load_dataset
    from hel.studies.p6_search_v2 import run_study

    data = run_study(
        args.out,
        load_harness(root / "tests/fixtures/search-agent-v0.1.0"),
        load_dataset("search-v2", "dev"),
        load_dataset("search-v2", "selection"),
        load_gate(),
    )
    print(f"Study: {args.out}")
    print(f"Protocol: {data['protocol_sha']}")
    print(f"Nominee: {data['nominee']['winner']['sha'] if data['nominee'] else 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
