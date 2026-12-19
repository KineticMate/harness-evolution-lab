"""Isolated controllers request scored DEV slates without seeing the evaluation panel."""

import ctypes
import json
import sys
from pathlib import Path


def main():
    _, code, profile, engine = sys.argv
    error = ctypes.c_char_p()
    if ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_init(
        profile.encode(), 0, ctypes.byref(error)
    ):
        raise RuntimeError(error.value)
    sys.path.insert(0, code)
    from scripts.p14_isolation import isolation_check

    from scripts.p14b_worker import Remote, rpc

    class Controller(Remote):
        def options(self, parent_id):
            self.parent = parent_id
            return super().options(parent_id)

        def propose(self, g, actions, legal):
            return rpc("slate", self.parent)

    isolation_check(Path.cwd())
    print(json.dumps({"ready": engine}), flush=True)
    hello = json.loads(input())
    lab = Controller(hello)
    if engine == "gear":
        from scripts.p14b_gepa import run

        result = run(hello["seed"], lab, slate=lab.propose)
    else:
        parent = lab.base
        plan = []
        for g in range(1, 6):
            if engine == "fixed":
                choices = [["constraint-filter"], ["mined-expansions"]][g - 1]
            else:
                choices = rpc("options", parent)
            decision = rpc("round", g, parent, choices)
            plan.append(dict(g=g, parent=parent, actions=choices, **decision))
            parent = decision["leader"]
            if decision["stop"]:
                break
        result = {"engine": engine, "generations": plan}
    print(json.dumps({"op": "done", "args": [result]}), flush=True)


if __name__ == "__main__":
    main()
