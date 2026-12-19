"""One read-only controller. Only the evaluator can see judgments and run tasks."""

import ctypes
import json
import random
import sys
from pathlib import Path


def search(engine, hello, lab):
    from scripts.p14b_hel import _actions
    from scripts.p14b_worker import rpc
    from scripts.product_proposer import choose

    rng = random.Random(hello["seed"])
    parent = lab.base
    plan = []
    for g in range(1, 6):
        if engine == "fixed":
            choices = {"actions": [["constraint-filter"], ["mined-expansions"]][g - 1]}
        elif engine == "current":
            choices = _actions("hel", g, parent, lab, rng)
        elif engine == "adaptive":
            choices = choose(g, parent, lab, rng)
        else:
            raise ValueError("Unknown search policy")
        choices.pop("options", None)
        decision = rpc("round", g, parent, choices["actions"])
        plan.append(dict(g=g, parent=parent, **choices, **decision))
        parent = decision["leader"]
        if decision["stop"]:
            break
    return {"engine": engine, "generations": plan}


def main():
    _, code, profile, engine = sys.argv
    error = ctypes.c_char_p()
    if ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_init(
        profile.encode(), 0, ctypes.byref(error)
    ):
        raise RuntimeError(error.value)
    sys.path.insert(0, code)
    from scripts.p14_isolation import isolation_check

    from scripts.p14b_worker import Remote

    isolation_check(Path.cwd())
    print(json.dumps({"ready": engine}), flush=True)
    hello = json.loads(input())
    lab = Remote(hello)
    if engine == "gear":
        from scripts.p14b_gepa import run

        result = run(hello["seed"], lab)
    else:
        result = search(engine, hello, lab)
    print(json.dumps({"op": "done", "args": [result]}), flush=True)


if __name__ == "__main__":
    main()
