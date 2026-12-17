"""Opt-in executable integration. Pytest's ordinary discovery excludes this file."""

import os
from pathlib import Path

from hel.core.util import canonical_json, read_json
from scripts.run_tool_trial import APPROVED, PARENT, experiment


def test_pinned_local_mutations_restore_the_parent():
    report = experiment(approved=os.environ.get("HEL_P9_TRIAL") == "reviewed-only")
    receipt = Path(__file__).resolve().parents[1] / "docs/research/p9-trial-v1.json"
    assert canonical_json(report) == canonical_json(read_json(receipt))
    assert report["workspace_removed"] and not report["deployment_authorized"]
    for row in report["trials"]:
        assert row["patch_sha256"] == APPROVED[row["patch_id"]]
        assert row["rollback_sha256"] == PARENT and row["rollback_replayed"]
        assert row["replays"][0] == row["replays"][1]
        assert row["replays"][0]["mounted_writes"] == 0
    assert [row["decision"]["verdict"] for row in report["trials"]] == ["REVIEW_ONLY", "REJECTED"]
