"""Replay both archived comparison matrices. Aggregate outputs only."""

import argparse
import json
import sqlite3
from pathlib import Path

from hel.studies.model_archive import audit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument(
        "--out", type=Path, required=True, help="New JSON outside the source archive"
    )
    args = parser.parse_args()
    root = args.root.resolve()
    out = args.out.resolve()
    if out.is_relative_to(root) or out.exists():
        parser.error("Choose a new file outside the source archive")
    try:
        report = audit(root)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError):
        parser.error("Incomplete, invalid or mismatched pilot archive. No report written.")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2, sort_keys=True)
        file.write("\n")
    for name, row in report["cells"].items():
        print(name, row["action_passes"], "action passes", row["usage_usd"], "USD")


if __name__ == "__main__":
    main()
