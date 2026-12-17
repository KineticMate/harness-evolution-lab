"""Measure local handoff.record wall time independently of deterministic replay."""

from __future__ import annotations

import json
from statistics import median
from time import perf_counter_ns
from typing import Any, cast

from hel.runtime import handoff
from hel.runtime.helpdesk import Delivery
from hel.runtime.trace import digest
from hel.runtime.workflow_study import CASES, FrozenCase


def _sample(case: FrozenCase) -> tuple[int, str]:
    start = perf_counter_ns()
    trace = handoff.record(
        mode=cast(Delivery, case.mode),
        stale=case.stale,
        missing_skill=case.missing_skill,
        cancel=case.cancel,
    )
    elapsed = perf_counter_ns() - start
    if trace.result["status"] != case.expected_status:
        raise ValueError("unexpected handoff outcome")
    return elapsed, digest(trace.model_dump(mode="json"))


def measure() -> dict[str, Any]:
    reference = {case.run_id: _sample(case)[1] for case in CASES}
    samples: dict[str, list[int]] = {case.run_id: [] for case in CASES}
    for _ in range(30):
        for case in CASES:
            elapsed, checksum = _sample(case)
            if checksum != reference[case.run_id]:
                raise ValueError("trace changed during timing")
            samples[case.run_id].append(elapsed)
    values = sorted(x for runs in samples.values() for x in runs)
    return {
        "scope": "local handoff.record only, one warmup per case, nearest-rank p95",
        "trace_sha256": reference,
        "samples_ns": samples,
        "count": len(values),
        "median_ms": median(values) / 1e6,
        "p95_ms": values[(95 * len(values) - 1) // 100] / 1e6,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), sort_keys=True, indent=2))
