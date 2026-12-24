"""The help desk of a small lamp shop: it reads a customer's message and says what to do next.

It has no model, so it always gives the same answer and costs nothing.
"""

import json
import re
import sys
from pathlib import Path


def answer(message):
    words = set(re.findall(r"[a-z]+", message.lower()))
    for line in Path("rules.txt").read_text().splitlines():
        known, arrow, action = line.partition("->")
        # The first rule that shares a word with the message decides.
        if arrow and words.intersection(known.split()):
            return action.strip()
    return "ask a person"


# HEL gives one task as JSON on standard input and reads the answer from standard output.
task = json.load(sys.stdin)
print(json.dumps({"output": answer(task["input"])}))
