"""Minimal external-style SDK cycle. Run from the repository root, offline."""

import json
from pathlib import Path

from hel.sdk import (
    EvaluationRequest,
    ReplayRequest,
    evaluate,
    evolve,
    load_dataset,
    load_harness,
    replay,
    report,
)


def main() -> None:
    baseline = load_harness("tests/fixtures/search-agent-v0.1.0")
    dev = load_dataset("search-v1", "dev")
    selection = load_dataset("search-v1", "selection")
    evaluation = evaluate(baseline, EvaluationRequest(dataset_id="search-v1", split="dev"))
    replayed = replay(ReplayRequest(run_id=evaluation.runs[0].run.run_id))
    evolution = evolve(baseline, dev, selection)
    paired = report(baseline, evolution.final, selection, Path("artifacts/sdk-example"))
    print(
        json.dumps(
            {
                "baseline_dev": evaluation.summary,
                "final_sha": evolution.final.sha,
                "replay_passed": replayed.passed,
                "delta_pp": paired.delta_pp,
                "evolution_rounds": len(evolution.rounds),
            }
        )
    )


if __name__ == "__main__":
    main()
