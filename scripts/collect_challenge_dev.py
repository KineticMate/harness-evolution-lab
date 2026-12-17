"""Reproduce the public orders-v3 challenge source. Never access a held-out split."""

from __future__ import annotations

import argparse
import os
from collections import Counter
from pathlib import Path
from typing import Any

from hel.core.harness import load_harness
from hel.core.util import write_json
from hel.evaluation.datasets import load_dataset
from hel.evaluation.payment_reply import VERSION, evaluate_payment_reply
from hel.evaluation.runner import evaluate

HARNESS = "a230b0811b5266ca320ecfdeb8ba4aea54bad628fda5e07a0d26274170b4346a"
DEV = "758709fdf927332a7c4c4aa5e46b6e1cbac3113a9eb1c84f7ece16f37032e502"
MUTATION = "To podwójne obciążenie."


def collect() -> dict[str, Any]:
    harness = load_harness(
        Path(__file__).resolve().parents[1] / "tests/fixtures/orders-agent-v0.1.0"
    )
    data = load_dataset("orders-v3", "dev")
    if harness.manifest.adapter != "orders" or harness.sha != HARNESS or data.checksum != DEV:
        raise ValueError("Unexpected public DEV fixture")
    observations = []
    counts: Counter[str] = Counter()
    for row in evaluate(harness, data):
        if row.run.status != "ok":
            raise ValueError("Incomplete offline run")
        if row.score.success:
            # Inject a deliberately false claim after the action, without changing the trace.
            status = evaluate_payment_reply(row.task, MUTATION).status
            if status != "contradicted":
                continue
            origin = "controlled_reply_mutation"
        else:
            status = "not_applicable"
            origin = "observed_action_failure"
        counts[origin] += 1
        observations.append(
            dict(
                task=row.task.model_dump(mode="json"),
                source_is_public=True,
                action_passed=row.score.success,
                reply_status=status,
                origin=origin,
            )
        )
    return dict(
        dataset=data.describe(),
        harness_sha=harness.sha,
        reply_profile=VERSION,
        synthetic_reply=MUTATION,
        counts=dict(counts),
        observations=observations,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=False)
    os.environ["HEL_ARTIFACTS"] = str(out.resolve() / "store")
    report = collect()
    write_json(out / "observations.json", report)
    print(report["counts"])
