"""Run the offline orders example with a correct and a faulty tool."""

import json

from hel.runtime.orders import run_demo

if __name__ == "__main__":
    for faulty in (False, True):
        print(json.dumps(run_demo(faulty=faulty)))
