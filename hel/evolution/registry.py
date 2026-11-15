"""Append-only audit log of harness status transitions."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from hel.core.util import artifact_root, canonical_json

STATUSES = (
    "DRAFT",
    "VALIDATED",
    "CANDIDATE",
    "SELECTED",
    "REJECTED",
    "RELEASE_READY",
    "CHAMPION",
    "ROLLED_BACK",
)


def record(harness_sha: str, status: str, **details: Any) -> None:
    if status not in STATUSES:
        raise ValueError(f"unknown status {status}")
    path = artifact_root() / "registry.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "harness_sha": harness_sha,
        "status": status,
        **details,
    }
    with path.open("a") as handle:
        handle.write(canonical_json(event) + "\n")


def history(harness_sha: str | None = None) -> list[dict[str, Any]]:
    path = artifact_root() / "registry.jsonl"
    if not path.exists():
        return []
    events = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [e for e in events if harness_sha is None or e["harness_sha"] == harness_sha]
