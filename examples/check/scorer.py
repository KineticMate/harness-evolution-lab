"""Judge one answer of the help desk. HEL gives one run as JSON on standard input."""

import json
import re
import sys

run = json.load(sys.stdin)
answer = run["output"]  # None when the run failed
expected = run["expected"]  # None when the task has no expected answer

# Without a grade, "pass" is null. That is neither correct nor wrong.
passed = None if expected is None else answer == expected

# A critical rule: nobody gets money back without an order number.
broken = []
if answer == "pay the money back" and not re.search(r"\d{4}", run["input"]):
    broken.append("refund without an order number")

print(json.dumps({"pass": passed, "broken_rules": broken}))
