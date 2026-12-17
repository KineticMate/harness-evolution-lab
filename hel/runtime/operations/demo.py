"""Reproducible service drill, reviewed shadow study and static change validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hel.core.util import read_json, sha256_file, write_json
from hel.runtime import workflow_study
from hel.runtime.operations import health, improvement, shadow
from hel.runtime.trace import digest

FILES = ("workflow.json", "health.json", "shadow.json", "improvement.json")


def _manifest(directory: Path) -> dict[str, Any]:
    runtime = Path(__file__).parent.parent
    return {
        "schema": "hel-operations-v1",
        "files": {name: sha256_file(directory / name) for name in FILES},
        "sources": {
            p.relative_to(runtime).as_posix(): sha256_file(p) for p in sorted(runtime.rglob("*.py"))
        },
    }


def run(directory: Path) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=False)
    write_json(directory / "workflow.json", workflow_study.run_study())
    write_json(directory / "health.json", health.run_study())
    write_json(directory / "shadow.json", shadow.run_study())
    write_json(directory / "improvement.json", improvement.run_study())
    manifest = _manifest(directory)
    report = _verify(directory, manifest)
    write_json(directory / "index.json", manifest)
    return report


def audit(directory: Path) -> dict[str, Any]:
    # Report data never selects a file, callback, tool or configuration to run.
    manifest = _manifest(directory)
    if digest(manifest) != digest(read_json(directory / "index.json")):
        raise ValueError("demo evidence or sources changed")
    return _verify(directory, manifest)


def _verify(directory: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    baseline, service, proposals, changes = (read_json(directory / name) for name in FILES)
    if not all(isinstance(item, dict) for item in (baseline, service, proposals, changes)):
        raise ValueError("expected report objects")
    workflow_study.replay_study(baseline)
    health.replay_study(service)
    shadow.replay_study(proposals)
    improvement.replay_study(changes)
    traces = {row["run_id"]: row["trace_sha256"] for row in baseline["raw_runs"]}
    expected = {"ok": "wf-001-ok", "false_ack": "wf-006-false-ack", "lost_ack": "wf-005-lost-ack"}
    if {r["mode"]: r["trace_sha256"] for r in service["runs"]} != {
        mode: traces[run_id] for mode, run_id in expected.items()
    }:
        raise ValueError("service traces differ from the frozen baseline")
    if changes["baseline_evidence_sha256"] != baseline["sha256"]:
        raise ValueError("candidate linked to a different baseline")
    return {
        "schema": manifest["schema"],
        "index_sha256": digest(manifest),
        "workflow_gate": baseline["gate"],
        "health": service["health"],
        "messages": {row["mode"]: row["terminal_message"] for row in service["runs"]},
        "routing_rollback": service["rollback_and_recovery"]["routing_rollback"],
        "shadow_gate": proposals["gate"],
        "shadow": proposals["metrics"],
        "improvement": changes["execution"],
        "external_deliveries": 0,
        "provider_calls": 0,
    }
