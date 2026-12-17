"""Restricted search controller. No task labels, challenge data or evaluation code."""

import ctypes
import json
import sys
from pathlib import Path


def rpc(method, *args):
    print(json.dumps({"op": method, "args": args}), flush=True)
    return json.loads(input())


class Remote:
    base = "base"

    def __init__(self, hello):
        self.base_sha = hello["sha"]
        self.families = hello["families"]
        self.categories = hello["categories"]

    def harness(self, candidate_id):
        from hel.core.harness import Harness
        from hel.core.types import HarnessManifest

        data = rpc("harness", candidate_id)
        return Harness(
            Path.cwd(), HarnessManifest.model_validate(data["manifest"]), data["files"], data["sha"]
        )

    def options(self, parent_id):
        from hel.core.types import Proposal

        return {key: Proposal.model_validate(p) for key, p in rpc("options", parent_id).items()}

    def evidence(self, parent_id):
        from hel.core.types import EvidencePack

        return EvidencePack.model_validate(rpc("evidence", parent_id))

    def scores(self, candidate_id, task_ids):
        return rpc("scores", candidate_id, list(task_ids))

    def create(self, generation, parent_id, candidate_id, action):
        return rpc("create", generation, parent_id, candidate_id, action)

    def finish(self, generation, incumbent_id):
        return rpc("finish", generation, incumbent_id)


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
    lab = Remote(hello)
    if engine == "gear":
        from scripts.p14b_gepa import run

        result = run(hello["seed"], lab)
    else:
        from scripts.p14b_hel import run

        result = run(engine, hello["seed"], lab)
    print(json.dumps({"op": "done", "args": [result]}), flush=True)


if __name__ == "__main__":
    main()
