#!/usr/bin/env python3
"""Summarize a pilot artifact store without executing agents or accessing secrets."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True, help="artifact store containing runs/")
    parser.add_argument("--datasets", type=Path, default=Path("datasets"))
    parser.add_argument("--out", type=Path, required=True, help="new JSON report path")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from hel.studies.pilot_summary import markdown, summarize

    report = summarize(args.store, args.datasets)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    args.out.with_suffix(".md").write_text(markdown(report))
    print(f"Report: {args.out}")
    print(f"Runs: {report['totals']['runs']}  Model calls: {report['totals']['model_calls']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
