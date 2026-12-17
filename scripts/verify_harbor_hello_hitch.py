#!/usr/bin/env python3
"""Verify the pinned Harbor fixture and two trusted offline implementations."""

from __future__ import annotations

import json
from dataclasses import asdict

from hel.adapters.harbor import load_hello_hitch_pack, run_trusted_solution


def main() -> int:
    pack = load_hello_hitch_pack()
    runs = [
        asdict(run_trusted_solution(pack, pack.task.task_id, runtime))
        for runtime in ("python", "shell")
    ]
    print(
        json.dumps({"source_commit": pack.source_commit, "task": pack.task.task_id, "runs": runs})
    )
    return 0 if all(run["passed"] for run in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
