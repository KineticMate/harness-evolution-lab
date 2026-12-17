"""Write a new, aggregate-only P11 orders shadow report outside the source archive."""

import argparse
import json
from pathlib import Path

from hel.studies.routing_archive import replay

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.resolve().is_relative_to(args.root.resolve()) or args.out.exists():
        parser.error("Choose a new file outside the source archive")
    report = replay(args.root)
    with args.out.open("x") as output:
        json.dump(report, output, indent=2, sort_keys=True, allow_nan=False)
        output.write("\n")
