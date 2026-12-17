#!/usr/bin/env python3
"""Read-only reconciliation of generation pilot receipts and cassettes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, required=True, help="pilot root containing account.sqlite"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="report JSON outside or inside pilot root"
    )
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    from hel.studies.generation_check import check, markdown

    report = check(args.root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    args.out.with_suffix(".md").write_text(markdown(report))
    print(f"Report: {args.out}")
    print(f"Anomalies: {len(report['anomalies'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
