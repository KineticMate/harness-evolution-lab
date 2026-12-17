"""Build the opt-in aggregate dashboard input outside the private pilot."""

import argparse
import json
from pathlib import Path

from hel.studies.business_calibration import calibrate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    args = parser.parse_args()
    report = calibrate(Path(__file__).resolve().parents[1] / "tests/fixtures/payment-v2")
    args.store.mkdir(parents=True, exist_ok=True)
    with (args.store / "business-calibration.json").open("x") as f:
        json.dump(report, f, indent=2, sort_keys=True)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
