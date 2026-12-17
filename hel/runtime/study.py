"""Local evidence bundle for skill selection, reliability, and bounded review."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hel.core.util import read_json, sha256_file, write_json
from hel.runtime import skill_study, workflow_study
from hel.runtime.trace import digest

FILES = (
    "skills.json",
    "workflow.json",
    "interactions.json",
    "ok.json",
    "false_ack.json",
    "lost_ack.json",
)
VERSION = "hel-runtime-study-v1"


def _index(directory: Path) -> dict[str, Any]:
    return {
        "schema": VERSION,
        "files": {name: sha256_file(directory / name) for name in FILES},
        "runtime": {p.name: sha256_file(p) for p in sorted(Path(__file__).parent.glob("*.py"))},
        "providers": [],
        "external_deliveries": 0,
    }


def run(directory: Path) -> dict[str, Any]:
    """Fail on an existing path and publish the index only after replay."""
    from hel.runtime.interactions import exercise

    directory.mkdir(parents=True, exist_ok=False)
    write_json(directory / "skills.json", skill_study.run_study())
    write_json(directory / "workflow.json", workflow_study.run_study())
    write_json(directory / "interactions.json", exercise(directory))
    evidence = _index(directory)
    report = _check(directory)
    write_json(directory / "index.json", evidence)
    return {**report, "index_sha256": digest(evidence)}


def _check(directory: Path) -> dict[str, Any]:
    from hel.runtime.interactions import check_interactions

    skills = read_json(directory / "skills.json")
    workflow = read_json(directory / "workflow.json")
    if skill_study.replay_study(skills).get("verified") is not True:
        raise ValueError("skill replay mismatch")
    workflow_study.replay_study(workflow)
    interactions = check_interactions(directory)
    return {
        "schema": VERSION,
        "replayed": list(FILES),
        "skills": {split: skills[split]["metrics"] for split in ("dev", "challenge")},
        "release": skills["release"],
        "workflow": workflow["metrics"],
        "gate": workflow["gate"],
        "interactions": interactions,
    }


def audit(directory: Path) -> dict[str, Any]:
    """Use only the fixed local protocol, regardless of report contents."""
    evidence = _index(directory)
    if digest(evidence) != digest(read_json(directory / "index.json")):
        raise ValueError("evidence or runtime changed")
    return {**_check(directory), "index_sha256": digest(evidence)}
