"""Restricted search controller. No task labels, challenge data or evaluation code."""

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

    isolation_check(Path.cwd())
    print(json.dumps({"ready": engine}), flush=True)
    hello = json.loads(input())
    from scripts.p14b_worker import Remote

    lab = Remote(hello)
    if engine == "hybrid":
        from scripts.p14c_hybrid import run

        result = run(hello["seed"], lab)
    elif engine == "gear":
        from scripts.p14b_gepa import run

        result = run(hello["seed"], lab)
    else:
        from scripts.p14b_hel import run

        result = run(engine, hello["seed"], lab)
    print(json.dumps({"op": "done", "args": [result]}), flush=True)


if __name__ == "__main__":
    main()
