"""Third-party deterministic adapter using only the public SDK in a new workspace."""

import hashlib
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from hel.sdk import (
    AgentOutput,
    EvaluationRequest,
    ReplayRequest,
    TaskInput,
    evaluate,
    load_harness,
    register_adapter,
    replay,
)


class ColorIndex:
    agent_id = "color-index"
    deterministic = local_only = True
    stateful = False
    repeats = max_workers = 1

    def validate(self, harness):
        return [] if harness.manifest.adapter == self.agent_id else ["Wrong adapter"]

    def tools(self, fixture_dir, world=None):
        return {}

    def fixture_sha(self, fixture_dir):
        return hashlib.sha256((fixture_dir / "dev.jsonl").read_bytes()).hexdigest()

    def run(self, task: TaskInput, harness, gateway, recorder) -> AgentOutput:
        indexed = json.loads(harness.files["index.json"])
        return AgentOutput(results=[indexed[task.query.lower()]])

    def diagnose(self, scored, spans, fixture_dir):
        return None

    def artifact_hints(self):
        return {}


def main(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    os.environ.update(HEL_ROOT=str(root), HEL_ARTIFACTS=str(root / "artifacts"))
    dataset = root / "datasets/colors-v1"
    harness_dir = root / "agent"
    dataset.mkdir(parents=True)
    harness_dir.mkdir()
    manifest = harness_dir / "harness.yaml"
    manifest.write_text(
        json.dumps(
            dict(
                harness_id="color-agent",
                schema_version=1,
                version="0.1.0",
                adapter="color-index",
                allowed_mutations=[],
                scoring_profile="ranked_retrieval_v1",
            )
        )
    )
    manifest.chmod(0o444)
    (harness_dir / "index.json").write_text(json.dumps({"blue": "p1", "orange": "p2"}))
    rows = [
        dict(
            id=f"task-{i}",
            family_id=name,
            query=name,
            category="colors",
            split="dev",
            dataset_version="1",
            relevant_groups=[[key]],
        )
        for i, (name, key) in enumerate([("Blue", "p1"), ("Orange", "p2")])
    ]
    (dataset / "dev.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    adapter = ColorIndex()
    (dataset / "MANIFEST.json").write_text(
        json.dumps(dict(version="1", checksums={"dev.jsonl": adapter.fixture_sha(dataset)}))
    )
    register_adapter(adapter)
    harness = load_harness(harness_dir)
    result = evaluate(harness, EvaluationRequest(dataset_id="colors-v1", split="dev"))
    replay_ok = all(replay(ReplayRequest(run_id=s.run.run_id)).passed for s in result.runs)
    if not replay_ok or result.summary["success"] != 1:
        raise RuntimeError("Adapter failed its local contract")
    print(
        json.dumps(
            {"tasks": len(rows), "replay": replay_ok, "model_calls": result.model_usage.calls}
        )
    )


if __name__ == "__main__":
    if len(sys.argv) > 2:
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} [LAB_ROOT]")
    if len(sys.argv) == 2:
        main(Path(sys.argv[1]).resolve())
    else:
        # Keep the minimal example directly runnable while leaving no artifacts in a
        # consumer's checkout. Passing LAB_ROOT remains useful for inspection.
        with TemporaryDirectory(prefix="hel-sdk-adapter-") as directory:
            main(Path(directory) / "lab")
