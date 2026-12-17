"""One read-only P14.2 arm. The parent owns labels, scoring and durable storage."""

import ctypes
import json
import socket
import sys
import time
from pathlib import Path


def isolation_check(root: Path) -> None:
    try:
        (root.parent / "canary").read_bytes()
    except PermissionError:
        pass
    else:
        raise RuntimeError("sibling read permitted")
    try:
        (root / "probe").touch()
    except PermissionError:
        pass
    else:
        raise RuntimeError("filesystem write permitted")
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
    except PermissionError:
        pass
    else:
        raise RuntimeError("socket bind permitted")


def main():
    root = Path.cwd()
    _, code, profile, engine = sys.argv
    # Install the deny-by-default profile before any non-stdlib imports or inputs.
    sandbox = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    error = ctypes.c_char_p()
    if sandbox.sandbox_init(profile.encode(), 0, ctypes.byref(error)) != 0:
        raise RuntimeError(error.value)
    isolation_check(root)
    sys.path.insert(0, code)
    extra = Path(code).parent / "executor-only"
    if engine == "executor":
        sys.path.insert(0, str(extra))
        from hel.adapters.search.index import load_index
        from scripts.p14_executor import execute

        print(json.dumps({"ready": engine}), flush=True)
        for stage in ("baseline", "candidate"):
            request = json.loads(input())
            if request["stage"] != stage:
                raise ValueError("unapproved executor stage")
            begin = time.monotonic()
            load_index.cache_clear()
            block = execute(stage, request["inputs"], root)
            block.update(stage=stage, wall_seconds=time.monotonic() - begin)
            print(json.dumps(block), flush=True)
        return
    for private in [
        extra / "hel/adapters/search/index.py",
        root.parent / (root.name + "-data") / "datasets/search-v1/catalog.json",
    ]:
        try:
            private.read_bytes()
        except PermissionError:
            continue
        raise RuntimeError("controller read executor data")
    if engine == "hel":
        from scripts.p14_hel import run
    else:
        from scripts.p14_gear import run

    print(json.dumps({"ready": engine}), flush=True)
    request = json.loads(input())
    ids = request["task_ids"]
    remaining = ["baseline", "candidate"]
    callback_seconds = 0.0

    def evaluate(stage):
        nonlocal callback_seconds
        begin = time.monotonic()
        if not remaining or stage != remaining.pop(0):
            raise ValueError("unexpected stage or retry")
        print(json.dumps({"request": stage}), flush=True)
        if input() != "continue":
            raise ValueError("paired stop")
        # Acknowledgement of complete exposure only. Never return rank lengths or scores.
        receipt = dict.fromkeys(ids, True)
        callback_seconds += time.monotonic() - begin
        return receipt

    begin = time.monotonic()
    metadata = run(request["seed"], ids, evaluate)
    if remaining:
        raise ValueError("missing stages")
    print(
        json.dumps(
            {
                "controller": metadata,
                "controller_seconds": time.monotonic() - begin - callback_seconds,
            }
        )
    )


if __name__ == "__main__":
    main()
