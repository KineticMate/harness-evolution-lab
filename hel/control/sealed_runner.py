"""Trusted sealed-holdout runner. Runs as its own process.

It is the only code path allowed to read the sealed split. Traces of sealed tasks
are written to a private artifact directory next to the sealed data, the number of
distinct checks is limited by a ledger, and only aggregates are printed.

Locally, ``TRUSTED_ENV`` is a process-level convention that prevents accidental access
from CLI/MCP/evolution code. Enforcing sealed isolation against an untrusted caller
requires mounting ``HEL_SEALED_DIR`` only inside a dedicated release CI job.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from hel.control.policy import load_gate
from hel.core.util import canonical_json, read_jsonl
from hel.evaluation.datasets import TRUSTED_ENV, sealed_dir
from hel.evaluation.report import aggregate_only

EXHAUSTED = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hel-sealed-runner")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args(argv)
    if os.environ.get(TRUSTED_ENV) != "1":
        print("sealed runner must be started by the release service", file=sys.stderr)
        return 2

    directory = sealed_dir(args.dataset)
    # Sealed traces must never land in the shared artifact store.
    os.environ["HEL_ARTIFACTS"] = str(directory / "private-artifacts")

    from hel.core.harness import load_harness
    from hel.evaluation.compare import compare_paired
    from hel.evaluation.datasets import load_dataset

    baseline = load_harness(Path(args.baseline))
    candidate = load_harness(Path(args.candidate))
    dataset = load_dataset(args.dataset, "sealed")

    ledger_path = directory / "ledger.jsonl"
    ledger = read_jsonl(ledger_path) if ledger_path.exists() else []
    ledger = [e for e in ledger if e["dataset_checksum"] == dataset.checksum]
    pair = {"baseline_sha": baseline.sha, "candidate_sha": candidate.sha}
    seen = any(all(e[k] == v for k, v in pair.items()) for e in ledger)
    budget = load_gate().release.max_holdout_queries
    if not seen and len(ledger) >= budget:
        print(
            f"sealed holdout exhausted ({len(ledger)}/{budget} checks used); "
            "rotate in a fresh sealed split",
            file=sys.stderr,
        )
        return EXHAUSTED
    if not seen:
        with ledger_path.open("a") as handle:
            entry = {
                **pair,
                "dataset_checksum": dataset.checksum,
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
            }
            handle.write(canonical_json(entry) + "\n")
        ledger.append(pair)

    report = compare_paired(baseline, candidate, dataset)
    aggregate = aggregate_only(report)
    print(
        json.dumps(
            {
                "report": aggregate.model_dump(),
                "queries_used": len(ledger),
                "queries_budget": budget,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
