"""One read-only controller. Only the evaluator can see judgments and run tasks."""

import ctypes
import json
import random
import sys
from pathlib import Path


def first_slate(actions, legal):
    """For the repair experiment, pair the old and new filter in two of three slots."""
    if "induced-span" not in legal:
        return actions
    shared = ["constraint-filter", "induced-span"]
    if not set(shared) <= set(legal):
        raise ValueError("Missing G1 control")
    return [*shared, next(action for action in actions if action not in shared)]


def transfer_slate(generation, actions, legal):
    if generation == 1:
        return first_slate(actions, legal)
    if generation == 3 and "intent-ranking" in legal:
        return list(dict.fromkeys(["intent-ranking", *actions]))[:3]
    if generation != 2 or "learned-retrieval" not in legal:
        return actions
    shared = [k for k in ("mined-expansions", "learned-retrieval") if k in legal]
    return list(dict.fromkeys([*shared, *actions]))[:3]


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
        options = choices.pop("options", {})
        if (
            (g == 1 and "induced-span" in options)
            or (g == 2 and "learned-retrieval" in options)
            or (g == 3 and "intent-ranking" in options)
        ):
            choices["native_plan"] = choices["actions"]
            choices["actions"] = transfer_slate(g, choices["native_plan"], options)
            if "selected_evidence" in choices:
                choices["native_evidence"] = choices.pop("selected_evidence")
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

        result = run(hello["seed"], lab, slate=transfer_slate)
    else:
        result = search(engine, hello, lab)
    print(json.dumps({"op": "done", "args": [result]}), flush=True)


if __name__ == "__main__":
    main()
